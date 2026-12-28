package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.Close
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.ListReadSkeletonSection
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.SnapshotStateList
import androidx.compose.runtime.snapshots.SnapshotStateMap
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.design.WriteError
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.IntakeAllergyAnswer
import com.dossiermd.data.IntakeAnswers
import com.dossiermd.data.IntakeCatalogOut
import com.dossiermd.data.IntakeConcept
import com.dossiermd.data.IntakeConditionAnswer
import com.dossiermd.data.IntakeDemographics
import com.dossiermd.data.IntakeFamilyHistoryAnswer
import com.dossiermd.data.IntakeField
import com.dossiermd.data.IntakeGroup
import com.dossiermd.data.IntakeImmunizationAnswer
import com.dossiermd.data.IntakeLifestyle
import com.dossiermd.data.IntakeLinkCreate
import com.dossiermd.data.IntakeLinkOut
import com.dossiermd.data.IntakeMedicationAnswer
import com.dossiermd.data.IntakeProcedureAnswer
import com.dossiermd.data.IntakeScreenerAnswer
import com.dossiermd.data.IntakeSubmissionSummaryOut
import com.dossiermd.data.QuestionnaireDefOut
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import kotlinx.coroutines.launch

/**
 * Guided health-history intake — the Android twin of the web `IntakeWizard`.
 *
 * A DATA-CAPTURE wizard: it renders the server's intake catalog GENERICALLY (never
 * hardcodes questions), collects everything into one [IntakeAnswers] across steps, then
 * submits a SINGLE payload — it does NOT open each add-dialog. Filled by an owner/member
 * in-app it applies immediately (server: owner is trusted). Reuses the onboarding wizard
 * chrome (progress + Back/Next/Skip + Finish) and the shared field patterns (ChipRow,
 * ToggleRow, DateField). Screeners referenced by a group are rendered inline from the
 * questionnaire catalog; scoring stays server-side.
 *
 * Also here: [SendIntakeLinkDialog] (mint/reveal-once/share/list/revoke a capability link)
 * and [IntakePendingReviewSection] (owner/admin approve/reject link-sourced submissions).
 * There is NO public fill page on Android — that is a browser-only unauthenticated flow;
 * Android mints + shares the link instead.
 */
@Composable
fun IntakeWizard(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    memberName: String,
    onDismiss: () -> Unit,
    onApplied: () -> Unit,
    open: Boolean = true,
) {
    var started by remember(repo, familyId, memberId) { mutableStateOf(false) }
    if (!open && !started) return
    androidx.compose.runtime.SideEffect { started = true }
    val catalogState by load(familyId) { repo.intakeCatalog(familyId) }
    val screenersState by load(familyId) { repo.api.questionnaireCatalog(familyId).questionnaires }
    val taxState by load(familyId) { repo.api.usage(familyId).preferred_taxonomy }
    val catalog = catalogState?.getOrNull()
    // Read-safe: optional questionnaires; the wizard states no result from them.
    val screenerDefs by androidx.compose.runtime.rememberUpdatedState(screenersState?.getOrNull().orEmpty())
    val preferred by androidx.compose.runtime.rememberUpdatedState(taxState?.getOrNull() ?: "none")
    val shownName by androidx.compose.runtime.rememberUpdatedState(memberName)
    val dismiss by androidx.compose.runtime.rememberUpdatedState(onDismiss)
    val applied by androidx.compose.runtime.rememberUpdatedState(onApplied)
    // The answers live in movable content: closing moves them out of the presentation below
    // instead of dropping them, and opening moves them back in.
    val wizard = remember(catalog, repo, familyId, memberId) {
        catalog?.let { loaded ->
            androidx.compose.runtime.movableContentOf { shown: Boolean, focusModifier: Modifier ->
                IntakeWizardBody(repo, familyId, memberId, shownName, loaded, screenerDefs, preferred,
                    { dismiss() }, { applied() }, shown, focusModifier)
            }
        }
    }
    // Twin: web IntakeDialog.tsx owns the wizard's presentation; the Android discard
    // confirmation is its structural child.
    // ONE presentation spans loading, a failed read and the wizard for as long as it is open.
    if (open) FocusPresentation { focusModifier ->
        if (wizard != null) wizard(true, focusModifier)
        else Dialog(onDismissRequest = onDismiss, properties = DialogProperties(usePlatformDefaultWidth = false)) {
            Surface(focusModifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                if (catalogState == null) Box(Modifier.fillMaxSize().padding(24.dp)) {
                    ListReadLoading(label = "Loading questionnaire", sections = listOf(ListReadSkeletonSection(rows = 3, leading = false)))
                } else Column(Modifier.fillMaxSize().padding(24.dp), verticalArrangement = Arrangement.Center,
                    horizontalAlignment = Alignment.CenterHorizontally) {
                    Text("Couldn't load the questionnaire.", style = MaterialTheme.typography.bodyLarge)
                    TextButton(onClick = onDismiss) { Text("Close") }
                }
            }
        }
    } else wizard?.invoke(false, Modifier)
}

// Holds every answer as Compose state so the wizard survives step navigation. List groups
// (medications/allergies/…) each own a growable list of entry maps; screeners own a qid→value
// map. Created once per loaded catalog (remember(catalog)).
internal class IntakeState(catalog: IntakeCatalogOut, screenerKeys: List<String>) {
    // "<group.key>::<field.id>" -> value (bools stored "true"/"false").
    val fieldValues = mutableStateMapOf<String, String>()
    val conditionSel = mutableStateMapOf<String, IntakeConcept>() // checklist picks, by label
    val otherConditions = mutableStateListOf<String>() // free-text additions
    private val lists: Map<String, SnapshotStateList<SnapshotStateMap<String, String>>> =
        catalog.groups.filter { it.kind == "list" }
            .associate { it.key to mutableStateListOf<SnapshotStateMap<String, String>>() }
    /** Whether anything has been entered — drives the discard confirmation. */
    fun clear() {
        fieldValues.clear(); conditionSel.clear(); otherConditions.clear()
        lists.values.forEach { it.clear() }; screenerAnswers.values.forEach { it.clear() }
    }
    fun hasAnyAnswer(): Boolean =
        fieldValues.values.any { it.isNotBlank() } ||
            conditionSel.isNotEmpty() ||
            otherConditions.isNotEmpty() ||
            lists.values.any { rows -> rows.isNotEmpty() } ||
            screenerAnswers.values.any { it.isNotEmpty() }

    val screenerAnswers: Map<String, SnapshotStateMap<String, Int>> =
        screenerKeys.associateWith { mutableStateMapOf<String, Int>() }

    fun entries(groupKey: String): SnapshotStateList<SnapshotStateMap<String, String>> =
        lists[groupKey] ?: mutableStateListOf()
    fun addEntry(groupKey: String) = lists[groupKey]?.add(mutableStateMapOf<String, String>())
    fun removeEntry(groupKey: String, index: Int) = lists[groupKey]?.removeAt(index)
}

@Composable
private fun IntakeWizardBody(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    memberName: String,
    catalog: IntakeCatalogOut,
    screenerDefs: List<QuestionnaireDefOut>,
    preferred: String,
    onDismiss: () -> Unit,
    onApplied: () -> Unit,
    open: Boolean = true,
    focusModifier: Modifier = Modifier,
) {
    val screenerKeys = remember(catalog) { catalog.groups.flatMap { it.screeners.orEmpty() }.distinct() }
    val state = remember(catalog) { IntakeState(catalog, screenerKeys) }
    // One Idempotency-Key for as long as these answers live: a Submit retried after the deadline
    // or a lost response replays the first submission, so the history is applied once.
    // The screener defs actually referenced by the catalog (order preserved).
    val activeScreeners = remember(screenerDefs, screenerKeys) {
        screenerKeys.mapNotNull { key -> screenerDefs.firstOrNull { it.key == key && canStartQuestionnaire(it) } }
    }

    val groups = catalog.groups
    val totalSteps = groups.size + 1 // + a final Review & submit step
    var step by remember { mutableStateOf(0) }
    // The one-shot submit, through the shared form-write state for its deadline: while it runs,
    // Back, Close, the edge-swipe and every footer button are off (a second tap would submit the
    // whole history twice), so a submit that never answered held the app's longest form with no
    // way out but a force-quit. On expiry the exits come back and every answer is still here.
    val submit = rememberCreateFormWrite(repo, familyId, memberId)
    val onReview = step == groups.size
    val invalidDose = state.entries("medications").any { row ->
        val raw = row["dose"].orEmpty()
        raw.isNotBlank() && parseNumber(raw) == null
    }

    // Back steps BACKWARDS through the wizard, which is what the footer button of the same name
    // does and what the gesture means everywhere else. Only a close with answers in hand asks.
    var confirmDiscard by remember { mutableStateOf(false) }
    var leaving by remember { mutableStateOf(false) }
    val requestClose = {
        if (!submit.busy) {
            if (submit.unconfirmed) leaving = true
            else if (submit.snapshot != null) onDismiss() // Refused: the answers stay for the next open.
            else if (state.hasAnyAnswer()) confirmDiscard = true else onDismiss()
        }
    }
    BackHandler(enabled = open) {
        if (!submit.busy) {
            if (!submit.editsLocked && step > 0) { submit.clear(); step -= 1 } else requestClose()
        }
    }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = { leaving = false; onDismiss() })
    if (open && confirmDiscard) {
        com.dossiermd.ui.design.ConfirmDialog(
            title = "Discard this health history?",
            body = "Nothing here has been saved yet — the wizard submits once, at the end. " +
                "Closing now loses every answer you've given.",
            confirmLabel = "Discard",
            dismissLabel = "Keep editing",
            destructive = true,
            onConfirm = { confirmDiscard = false; state.clear(); step = 0; submit.clear(); onDismiss() },
            onDismiss = { confirmDiscard = false },
        )
    }

    if (open) Dialog(onDismissRequest = requestClose,
        properties = DialogProperties(usePlatformDefaultWidth = false, dismissOnBackPress = false)) {
    Surface(focusModifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
    Column(Modifier.fillMaxSize().statusBarsPadding().imePadding()) {
        // Top bar
        Row(
            Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 8.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("Health history", modifier = Modifier.routeFocusFallback(), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                Text(memberName, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            IconButton(enabled = !submit.busy, onClick = requestClose) { Icon(Icons.Outlined.Close, contentDescription = "Close") }
        }
        LinearProgressIndicator(
            progress = { (step + 1) / totalSteps.toFloat() },
            modifier = Modifier.fillMaxWidth().semantics { contentDescription = "Step ${step + 1} of $totalSteps" },
        )

        // Body
        Column(
            Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (onReview) {
                ReviewStep(memberName, buildAnswers(state, activeScreeners, preferred))
                if (invalidDose) com.dossiermd.ui.design.WriteError("Enter a valid medication dose before submitting. Go back to Medications to correct it.")
            } else {
                GroupStep(groups[step], state, activeScreeners)
            }
            FormActionMessage(submit.error, networkFormBlockReason(OfflineState.offline), onRetry = if (submit.canRetry) ({ submit.retry() }) else null, failureRevision = submit.failureRevision, onStartNewAfterReview = if (submit.phase == WritePhase.PARKED) ({ submit.startNewAfterReview() }) else null)
        }

        // Footer
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        Row(
            Modifier.fillMaxWidth().navigationBarsPadding().padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            TextButton(enabled = step > 0 && !submit.editsLocked, onClick = { submit.clear(); step-- }) { Text("Back") }
            Spacer(Modifier.weight(1f))
            if (!onReview) {
                TextButton(enabled = !submit.editsLocked, onClick = { submit.clear(); step++ }) { Text("Skip") }
                Button(enabled = !submit.editsLocked, onClick = { submit.clear(); step++ }) { Text("Next") }
            } else {
                Button(
                    enabled = !submit.editsLocked && !invalidDose,
                    onClick = {
                        if (invalidDose) return@Button
                        val answers = buildAnswers(state, activeScreeners, preferred)
                        submit.runKeyed(repo, familyId, memberId, "members/$memberId/intake-submissions",
                            com.dossiermd.data.IntakeSubmissionCreate(answers),
                            write = { frozen -> repo.api.submitIntake(frozen.owner.familyId, frozen.owner.subjectId, frozen.requestBody(), frozen.key) },
                            onSuccess = { onApplied() })
                    },
                ) { Text(if (submit.busy) "Saving…" else "Submit") }
            }
        }
    }
    }
    }
}

/** Render one catalog group into [state], dispatching on its `kind`. */
@Composable
private fun GroupStep(
    group: IntakeGroup,
    state: IntakeState,
    activeScreeners: List<QuestionnaireDefOut>,
) {
    Text(group.label, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
    group.description?.let { MutedText(it) }

    when (group.kind) {
        "fields" -> group.questions.orEmpty().forEach { field ->
            IntakeFieldInput(
                field = field,
                value = state.fieldValues["${group.key}::${field.id}"].orEmpty(),
                onChange = { state.fieldValues["${group.key}::${field.id}"] = it },
            )
        }
        "conditions" -> ConditionsStep(group, state)
        "list" -> ListStep(group, state)
    }

    // Optional embedded scored screeners (rendered inline from the questionnaire catalog).
    if (!group.screeners.isNullOrEmpty() && activeScreeners.isNotEmpty()) {
        val forThisGroup = activeScreeners.filter { it.key in group.screeners.orEmpty() }
        forThisGroup.forEach { def -> ScreenerCard(def, state.screenerAnswers[def.key]) }
    }
}

/** A body-system checklist of common issues + a free-text "Other" adder. */
@Composable
private fun ConditionsStep(group: IntakeGroup, state: IntakeState) {
    group.by_system.orEmpty().forEach { system ->
        Text(system.label, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
        FlowChips(
            options = system.items.orEmpty().map { it.label },
            selected = { it in state.conditionSel },
            onToggle = { label ->
                val concept = system.items.orEmpty().firstOrNull { it.label == label } ?: IntakeConcept(label)
                if (label in state.conditionSel) state.conditionSel.remove(label) else state.conditionSel[label] = concept
            },
        )
    }
    // Free-text "Other" conditions.
    var otherText by remember { mutableStateOf("") }
    Text("Anything else", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        OutlinedTextField(
            value = otherText,
            onValueChange = { otherText = it },
            label = { Text("Add a condition") },
            singleLine = true,
            modifier = Modifier.weight(1f),
        )
        OutlinedButton(
            enabled = otherText.isNotBlank(),
            onClick = { state.otherConditions.add(otherText.trim()); otherText = "" },
        ) { Text("Add") }
    }
    if (state.otherConditions.isNotEmpty()) {
        FlowChips(
            options = state.otherConditions.toList(),
            selected = { true },
            onToggle = { state.otherConditions.remove(it) },
        )
        MutedText("Tap an added condition to remove it.")
    }
}

/** A repeatable entry list (medications, allergies, procedures, family history, vaccines). */
@Composable
private fun ListStep(group: IntakeGroup, state: IntakeState) {
    val entries = state.entries(group.key)
    entries.forEachIndexed { index, entry ->
        Card(
            Modifier.fillMaxWidth(),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            border = androidx.compose.foundation.BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
        ) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                    Text("#${index + 1}", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    TextButton(onClick = { state.removeEntry(group.key, index) }) {
                        Text("Remove", color = MaterialTheme.colorScheme.error)
                    }
                }
                group.entry_fields.orEmpty().forEach { field ->
                    IntakeFieldInput(
                        field = field,
                        value = entry[field.id].orEmpty(),
                        onChange = { entry[field.id] = it },
                    )
                }
            }
        }
    }
    OutlinedButton(onClick = { state.addEntry(group.key) }, modifier = Modifier.fillMaxWidth()) {
        Icon(Icons.Outlined.Add, contentDescription = null, modifier = Modifier.size(18.dp))
        Spacer(Modifier.width(6.dp))
        Text("Add ${entryNoun(group.key)}")
    }
    if (entries.isEmpty()) MutedText("Nothing added yet — this section is optional.")
}

private fun entryNoun(groupKey: String): String = when (groupKey) {
    "medications" -> "medication"
    "allergies" -> "allergy / intolerance"
    "procedures" -> "procedure"
    "family_history" -> "family condition"
    "immunizations" -> "vaccine"
    else -> "entry"
}

/** One generic intake field, dispatching on `kind`. `multi` and coded-`concept` fall back
 *  to plain inputs today (free text always works) — see parity notes for the deferred
 *  concept-autocomplete + multi picker. */
@Composable
private fun IntakeFieldInput(field: IntakeField, value: String, onChange: (String) -> Unit) {
    val labelWithHint = field.label + if (field.optional != false) "" else " *"
    when (field.kind) {
        "bool" -> ToggleRow(field.label, value == "true") { onChange(if (it) "true" else "false") }
        "choice" -> {
            Text(labelWithHint, style = MaterialTheme.typography.bodyMedium)
            ChipRow(field.options.orEmpty().map { it.value to it.label }, value) { onChange(it) }
        }
        "date" -> DateField(field.label, value, onChange = onChange)
        "number" -> if (field.id == "dose") DecimalField(
            value = value, label = labelWithHint, onChange = { raw, _ -> onChange(raw) },
            error = if (value.isNotBlank() && parseNumber(value) == null) "Enter a number using a dot or comma." else null,
            modifier = Modifier.fillMaxWidth(),
        ) else OutlinedTextField(
            value = value,
            onValueChange = { text -> onChange(text.filter { it.isDigit() || it == '.' }) },
            label = { Text(labelWithHint) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
            modifier = Modifier.fillMaxWidth(),
        )
        else -> OutlinedTextField( // text | concept | multi (fallback)
            value = value,
            onValueChange = onChange,
            label = { Text(labelWithHint) },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

/** An inline scored screener (e.g. AUDIT-C) rendered generically from the
 *  questionnaire catalog. Only fully-answered screeners are submitted (scoring is
 *  server-side; this mirrors the assessment "complete" gate). */
@Composable
internal fun ScreenerCard(def: QuestionnaireDefOut, answers: SnapshotStateMap<String, Int>?) {
    if (answers == null) return
    Card(
        Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = androidx.compose.foundation.BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(def.name, fontWeight = FontWeight.SemiBold)
            MutedText(def.instructions + " · Optional — answer all questions to include it.")
            QuestionnaireAttribution(def.attribution)
            def.questions.forEachIndexed { qi, q ->
                Text("${qi + 1}. ${q.text}", fontWeight = FontWeight.Medium, style = MaterialTheme.typography.bodyMedium)
                if (q.input == "count") {
                    var raw by remember(q.id) { mutableStateOf(answers[q.id]?.toString() ?: "") }
                    OutlinedTextField(
                        value = raw,
                        onValueChange = { text ->
                            raw = text
                            val v = text.trim().toIntOrNull()
                            if (v != null && v >= q.count_min && v <= q.count_max) answers[q.id] = v else answers.remove(q.id)
                        },
                        label = { Text("${q.count_min}–${q.count_max}") },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.fillMaxWidth(),
                    )
                } else {
                    q.options.forEach { o ->
                        val selected = answers[q.id] == o.value
                        Row(
                            Modifier.fillMaxWidth()
                                .border(
                                    1.dp,
                                    if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant,
                                    RoundedCornerShape(8.dp),
                                )
                                .background(
                                    if (selected) MaterialTheme.colorScheme.primary.copy(alpha = 0.10f) else Color.Transparent,
                                    RoundedCornerShape(8.dp),
                                )
                                .clickable { answers[q.id] = o.value }
                                .padding(horizontal = 10.dp, vertical = 8.dp),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(o.label, style = MaterialTheme.typography.bodyMedium)
                            Text(o.value.toString(), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
            val complete = allAnswered(def, answers)
            Text(
                if (complete) "Will be included" else "Answer all questions to include this",
                style = MaterialTheme.typography.labelSmall,
                color = if (complete) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** Wrapping row of toggle chips (a simple wrap via FlowRow). */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun FlowChips(options: List<String>, selected: (String) -> Boolean, onToggle: (String) -> Unit) {
    androidx.compose.foundation.layout.FlowRow(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        options.forEach { label ->
            FilterChip(selected = selected(label), onClick = { onToggle(label) }, label = { Text(label) })
        }
    }
}

@Composable
private fun ReviewStep(memberName: String, answers: IntakeAnswers) {
    MutedText(VoiceLabels.PRIVATE_CREATION)
    Text("Review & submit", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
    MutedText("This will be saved to $memberName's record. You can go back to change anything.")
    val rows = listOf(
        "Profile details" to (if (answers.demographics != null) 1 else 0),
        "Conditions" to answers.conditions.size,
        "Medications" to answers.medications.size,
        "Allergies & intolerances" to answers.allergies.size,
        "Surgeries & procedures" to answers.procedures.size,
        "Family history" to answers.family_history.size,
        "Vaccinations" to answers.immunizations.size,
        "Lifestyle" to (if (answers.lifestyle != null) 1 else 0),
        "Questionnaires" to answers.screeners.size,
    )
    Card(
        Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = androidx.compose.foundation.BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        Column(Modifier.padding(12.dp)) {
            rows.forEach { (label, count) ->
                Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(label, style = MaterialTheme.typography.bodyMedium)
                    Text(
                        if (count > 0) count.toString() else "—",
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                        color = if (count > 0) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

// --- answer assembly (pure) ------------------------------------------------

private fun IntakeState.fv(group: String, id: String): String = fieldValues["$group::$id"]?.trim().orEmpty()

private fun buildAnswers(
    state: IntakeState,
    activeScreeners: List<QuestionnaireDefOut>,
    preferred: String,
): IntakeAnswers {
    val demographics = run {
        val sex = state.fv("demographics", "sex").ifBlank { null }
        val bdate = state.fv("demographics", "birth_date").ifBlank { null }
        val blood = state.fv("demographics", "blood_type").ifBlank { null }
        if (sex == null && bdate == null && blood == null) null
        else IntakeDemographics(sex = sex, birth_date = bdate, blood_type = blood)
    }
    val lifestyle = run {
        val sm = state.fv("lifestyle", "smoking").ifBlank { null }
        val al = state.fv("lifestyle", "alcohol").ifBlank { null }
        val ex = state.fv("lifestyle", "exercise").ifBlank { null }
        if (sm == null && al == null && ex == null) null else IntakeLifestyle(sm, al, ex)
    }
    val conditions = state.conditionSel.values.map { c ->
        val (cs, code) = codeFor(c, preferred)
        IntakeConditionAnswer(label = c.label, display = c.label, code_system = cs, code = code)
    } + state.otherConditions.filter { it.isNotBlank() }.map { IntakeConditionAnswer(label = it.trim()) }

    val medications = state.entries("medications").mapNotNull { e ->
        val name = e["name"]?.trim().orEmpty()
        if (name.isBlank()) null else IntakeMedicationAnswer(
            name = name,
            dose = e["dose"]?.let { parseNumber(it) },
            dose_unit = e["dose_unit"]?.trim()?.ifBlank { null },
            frequency = e["frequency"]?.ifBlank { null },
            route = e["route"]?.ifBlank { null },
        )
    }
    val allergies = state.entries("allergies").mapNotNull { e ->
        val substance = e["substance"]?.trim().orEmpty()
        if (substance.isBlank()) null else IntakeAllergyAnswer(
            substance = substance,
            type = e["type"]?.ifBlank { null },
            reaction = e["reaction"]?.trim()?.ifBlank { null },
            severity = e["severity"]?.ifBlank { null },
        )
    }
    val procedures = state.entries("procedures").mapNotNull { e ->
        val name = e["name"]?.trim().orEmpty()
        if (name.isBlank()) null else IntakeProcedureAnswer(
            name = name,
            year = e["year"]?.trim()?.toIntOrNull(),
            facility = e["facility"]?.trim()?.ifBlank { null },
        )
    }
    val familyHistory = state.entries("family_history").mapNotNull { e ->
        val cond = e["condition"]?.trim().orEmpty()
        if (cond.isBlank()) null else IntakeFamilyHistoryAnswer(
            condition = cond,
            relative = e["relative"]?.ifBlank { null },
            hereditary = e["hereditary"]?.let { it == "true" },
        )
    }
    val immunizations = state.entries("immunizations").mapNotNull { e ->
        val v = e["vaccine"]?.trim().orEmpty()
        if (v.isBlank()) null else IntakeImmunizationAnswer(vaccine = v, date = e["date"]?.ifBlank { null })
    }
    val screeners = activeScreeners.mapNotNull { def ->
        val ans = state.screenerAnswers[def.key]?.toMap().orEmpty()
        if (ans.isNotEmpty() && allAnswered(def, ans)) IntakeScreenerAnswer(def.key, ans) else null
    }
    return IntakeAnswers(
        demographics = demographics,
        conditions = conditions,
        medications = medications,
        allergies = allergies,
        procedures = procedures,
        family_history = familyHistory,
        immunizations = immunizations,
        lifestyle = lifestyle,
        screeners = screeners,
    )
}

/** Resolve a checklist concept's code under the unit's preferred taxonomy — mirrors how
 *  AddRecordDialog tags a suggestion "with the code it would apply under preferred_taxonomy".
 *  `none` (or a concept lacking that code) → free text only, which always works. */
private fun codeFor(c: IntakeConcept, preferred: String): Pair<String?, String?> = when (preferred) {
    "icd10" -> if (!c.icd10.isNullOrBlank()) "icd10" to c.icd10 else null to null
    "snomed" -> if (!c.snomed.isNullOrBlank()) "snomed" to c.snomed else null to null
    else -> null to null
}

// --- capability link: mint / reveal-once / share / list / revoke -----------

// Native review/link copy. TWIN: iOS Screens/IntakeWizard.swift; the review strings match
// web components/IntakeCard.tsx. The fixed refusal sentences live in ui/IntakeMessages.kt.
internal const val INTAKE_NO_ANSWERS = "No answers were provided."
internal const val INTAKE_VIEW_DETAILS = "View submitted details"
internal const val INTAKE_HIDE_DETAILS = "Hide submitted details"
internal const val INTAKE_REFRESH = "Refresh"
internal const val INTAKE_REVOKE_FAILED = "Couldn't revoke the link."

/** The dialog's use limit: a whole number from [INTAKE_MAX_USES_MIN] to [INTAKE_MAX_USES_MAX] (ASCII
 *  digits, surrounding space ignored), else null — and Create stays disabled with
 *  [INTAKE_MAX_USES_INVALID_MESSAGE]. TWIN: web `parseMaxUses` (components/IntakeLinkDialog.tsx) ↔
 *  iOS `parseMaxUses` (Screens/IntakeWizard.swift). */
internal fun parseMaxUses(value: String): Int? {
    val text = value.trim()
    if (text.length !in 1..3 || !text.all { it in '0'..'9' }) return null
    return text.toInt().takeIf { it in INTAKE_MAX_USES_MIN..INTAKE_MAX_USES_MAX }
}

/** The mint body from the dialog's fields. TWIN: iOS `intakeLinkCreate` (Screens/IntakeWizard.swift). */
internal fun intakeLinkCreate(expiryDays: String, passwordProtect: Boolean, recipientEmail: String, maxUses: Int) =
    IntakeLinkCreate(
        expires_in_days = expiryDays.toIntOrNull()?.coerceIn(1, 365) ?: 14,
        password_protect = passwordProtect,
        recipient_email = recipientEmail.trim().ifBlank { null },
        max_uses = maxUses,
    )

/**
 * Send an intake questionnaire to a relative (no account) to fill on the web. Mints a
 * capability link (expiry + password toggle + optional email, and — under Advanced options — how
 * many submissions it accepts), reveals the URL + password ONCE (reusing the recovery-phrase/
 * report-link show-once pattern), shares it via the Android share sheet, and lists/revokes active
 * links. A link that reached its limit says so and offers "Create new link" (a NEW link; nothing
 * renews an old one). Owner/admin only.
 */
@Composable
fun SendIntakeLinkDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    memberName: String,
    onDismiss: () -> Unit,
) = androidx.compose.runtime.key(repo, familyId, memberId) {
    // Keyed so a late mint answer from another family or person dies with its scope.
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val sharing = rememberSharingAuth(repo, familyId)
    var refresh by remember { mutableStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var created by remember { mutableStateOf<IntakeLinkOut?>(null) }
    var expiryDays by remember { mutableStateOf("14") }
    var recipientEmail by remember { mutableStateOf("") }
    var passwordProtect by remember { mutableStateOf(true) }
    var advanced by remember { mutableStateOf(false) }
    var maxUses by remember { mutableStateOf("$INTAKE_MAX_USES_DEFAULT") }
    val links by load(memberId to refresh) { repo.intakeLinks(familyId, memberId) }

    // The link and its password are both sensitive: whoever holds them can open the questionnaire.
    fun copy(label: String, value: String, toast: String) {
        copyShareText(context, label, value, sensitive = true)
        android.widget.Toast.makeText(context, toast, android.widget.Toast.LENGTH_SHORT).showUnlessLocked()
    }
    fun shareUrl(url: String) {
        val send = android.content.Intent(android.content.Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(android.content.Intent.EXTRA_TEXT, url)
        }
        runCatching { context.startActivity(android.content.Intent.createChooser(send, "Share intake link")) }
    }
    // One mint at a time, never retried on its own. A failure keeps every field and reveals nothing.
    val limit = parseMaxUses(maxUses)
    fun mint() {
        val uses = limit ?: return
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                val body = intakeLinkCreate(expiryDays, passwordProtect, recipientEmail, uses)
                created = sharing.runSharing { stepUp -> repo.createIntakeLink(familyId, memberId, body, stepUp) }
                refresh++
            } catch (failure: Exception) {
                if (failure is kotlinx.coroutines.CancellationException && failure !is kotlinx.coroutines.TimeoutCancellationException) throw failure
                error = intakeErrorMessage(failure) ?: friendlyWriteError(failure, "Couldn't create the link.")
            } finally { busy = false }
        }
    }
    fun revoke(link: IntakeLinkOut) {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    repo.deleteIntakeLink(familyId, link.id)
                }
                if (created?.id == link.id) created = null
                refresh++
            } catch (failure: Exception) {
                if (failure is kotlinx.coroutines.CancellationException && failure !is kotlinx.coroutines.TimeoutCancellationException) throw failure
                error = intakeErrorMessage(failure) ?: friendlyWriteError(failure, INTAKE_REVOKE_FAILED)
            } finally { busy = false }
        }
    }

    FormDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        confirmButton = {
            Button(enabled = !busy && limit != null, onClick = { mint() }) { Text(if (busy) "Creating…" else "Create link") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Close") } },
        title = { Text("Send intake questionnaire") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                MutedText(
                    "Send $memberName a secure link to fill in their own health history. It opens in " +
                        "a browser; what they submit lands in your review queue to approve.",
                )
                error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                OutlinedTextField(
                    value = expiryDays,
                    onValueChange = { expiryDays = it.filter(Char::isDigit).take(3) },
                    label = { Text("Expires in (days)") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = recipientEmail,
                    onValueChange = { recipientEmail = it },
                    label = { Text("Email to (optional)") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
                    modifier = Modifier.fillMaxWidth(),
                )
                if (recipientEmail.isNotBlank()) {
                    MutedText("This emails the link to that address. Make sure it's the right recipient.")
                }
                ToggleRow("Password protect (recommended)", passwordProtect) { passwordProtect = it }
                TextButton(onClick = { advanced = !advanced }) {
                    Text(if (advanced) "Hide advanced options" else "Advanced options")
                }
                if (advanced) {
                    OutlinedTextField(
                        value = maxUses,
                        onValueChange = { maxUses = it.filter(Char::isDigit).take(3) },
                        label = { Text("Maximum submissions") },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    limit?.let { MutedText(maxUsesHint(it)) }
                }
                // Refused before sending, as on web; visible even with the options folded away.
                if (limit == null) Text(INTAKE_MAX_USES_INVALID_MESSAGE, color = MaterialTheme.colorScheme.error)
                // Shown ONCE, right after creation — the token is hashed at rest and the
                // password only ever exists here, so we can never display either again.
                created?.let { link ->
                    link.url?.let { url ->
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        MutedText(
                            "New link — copy or share it now. For security it's shown only once; " +
                                "if lost, revoke it and create a new one." +
                                if (link.emailed) " A copy was emailed to the recipient." else "",
                        )
                        RowItem(title = url, subtitle = "Tap to copy link", onClick = { copy("intake link", url, "Link copied") })
                        TextButton(onClick = { shareUrl(url) }) { Text("Share") }
                    }
                    if (link.emailed && link.password_protected) MutedText(SHARE_PASSWORD_EMAIL_NOTE)
                    link.password?.let { pw ->
                        RowItem(
                            title = pw,
                            subtitle = "Password · shown only once · tap to copy",
                            onClick = { copy("intake password", pw, "Password copied") },
                        )
                    }
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                MutedText("Active links — tap to revoke. Links are shown in full only when created.")
                ListState(links, empty = "No active links.") { list ->
                    list.filter { it.revoked_at == null }.forEach { link ->
                        RowItem(
                            title = "Created ${fmtDate(link.created_at)}",
                            subtitle = "Expires ${fmtDate(link.expires_at)} · ${usageLine(link.use_count, link.max_uses)}" +
                                (if (link.password_protected) " · password-protected" else "") + " · tap to revoke",
                            onClick = { revoke(link) },
                        )
                        if (intakeLinkExhausted(link.use_count, link.max_uses)) {
                            MutedText(INTAKE_LINK_EXHAUSTED_MESSAGE)
                            OutlinedButton(enabled = !busy && limit != null, onClick = { mint() }) { Text("Create new link") }
                        }
                    }
                }
            }
        },
    )
}

// --- pending review (link-sourced submissions) -----------------------------

/** One row's saved answers: absent until its details are opened. TWIN: iOS `IntakeDetail`. */
internal sealed interface IntakeDetail {
    data object Loading : IntakeDetail
    data object Failed : IntakeDetail
    data class Loaded(val answers: Map<String, Any?>?) : IntakeDetail
}

/**
 * Owner/admin review queue for a person: link-sourced intake submissions land PENDING and
 * are applied only after review. The list is metadata only — keyset pages the SERVER filters on
 * `member_id`, with "Load more" when it stopped early — and a row's answers are fetched
 * only when its details are opened. Approve needs that row's loaded answers; reject writes nothing
 * and does not. Renders nothing when there's nothing pending. [externalRefresh] lets the person
 * screen force a reload; [onReviewed] fires after an approve/reject so the caller can refresh the
 * person's data. Connected-only: no vault, no offline queue.
 */
@Composable
fun IntakePendingReviewSection(
    repo: DossierMDRepository,
    session: com.dossiermd.data.Session,
    familyId: String,
    memberId: String,
    externalRefresh: Int = 0,
    onReviewed: () -> Unit,
) {
    if (session.activeFamilyId != familyId || !canManage(session)) return
    androidx.compose.runtime.key(session.me.id, familyId, session.role) {
        val scope = rememberCoroutineScope()
        var refresh by remember { mutableStateOf(0) }
        var reviewError by remember { mutableStateOf<String?>(null) }
        var offerRefresh by remember { mutableStateOf(false) }
        var busy by remember { mutableStateOf(false) }
        // Answers per submission, for this login/family/role only (the key above drops them).
        // `generation` retires a detail read that was on the wire when the list was invalidated.
        val details = remember { mutableStateMapOf<String, IntakeDetail>() }
        var generation by remember { mutableStateOf(0) }
        val subs by load(Triple(memberId, refresh, externalRefresh)) {
            repo.intakeSubmissionHistory(familyId, memberId = memberId, status = "pending")
        }
        val more = rememberHistoryContinuation(subs?.getOrNull(), { it.id }) { cursor ->
            repo.intakeSubmissionHistory(familyId, memberId = memberId, status = "pending", cursor = cursor)
        }
        val pending = more.items.orEmpty()

        fun invalidate() {
            generation++
            details.clear()
            refresh++
        }
        fun openDetail(id: String) {
            if (details[id] is IntakeDetail.Loaded || details[id] == IntakeDetail.Loading) return
            val started = generation
            details[id] = IntakeDetail.Loading
            scope.launch {
                val outcome = boundedRead { repo.intakeSubmission(familyId, id) }
                if (started == generation) {
                    details[id] = outcome.fold({ IntakeDetail.Loaded(it.answers) }, { IntakeDetail.Failed })
                }
            }
        }
        fun review(id: String, approve: Boolean) {
            if (busy) return
            busy = true
            reviewError = null
            offerRefresh = false
            scope.launch {
                try {
                    kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                        if (approve) repo.applyIntakeSubmission(familyId, id) else repo.rejectIntakeSubmission(familyId, id)
                    }
                    invalidate()
                    onReviewed()
                } catch (error: Exception) {
                    if (error is kotlinx.coroutines.CancellationException && error !is kotlinx.coroutines.TimeoutCancellationException) throw error
                    val mapped = intakeErrorMessage(error)
                    offerRefresh = mapped == INTAKE_ALREADY_REVIEWED_MESSAGE
                    reviewError = mapped ?: if (error is retrofit2.HttpException && error.code() == 404) {
                        "This submission is no longer available."
                    } else {
                        friendlyWriteError(error, if (approve) "Could not approve this submission." else "Could not reject this submission.")
                    }
                } finally { busy = false }
            }
        }

        subs?.exceptionOrNull()?.let { error ->
            WriteError(if (error is retrofit2.HttpException && error.code() == 404)
                "This submission is no longer available." else "Couldn't load intake submissions. Try again.")
        }
        // Avoid a labelled return inside Compose's inline key block (invalid JVM bytecode).
        if (pending.isNotEmpty() || !more.complete) SectionCard(
            // A loaded prefix is never presented as the total.
            if (more.complete) "Intake to review (${pending.size})" else "Intake to review",
        ) {
            MutedText("These histories were submitted via a link. Approve to add them to the record, or reject.")
            MutedText(VoiceLabels.PRIVATE_CREATION)
            if (!more.complete) MutedText(loadedCountLabel(pending.size))
            reviewError?.let { WriteError(it) }
            if (offerRefresh) {
                TextButton(onClick = { offerRefresh = false; reviewError = null; invalidate() }) { Text(INTAKE_REFRESH) }
            }
            pending.forEach { sub ->
                PendingSubmissionRow(
                    sub = sub,
                    detail = details[sub.id],
                    busy = busy,
                    onOpen = { openDetail(sub.id) },
                    onApprove = { review(sub.id, approve = true) },
                    onReject = { review(sub.id, approve = false) },
                )
            }
            HistoryContinuation(more)
        }
    }
}

@Composable
private fun PendingSubmissionRow(
    sub: IntakeSubmissionSummaryOut,
    detail: IntakeDetail?,
    busy: Boolean,
    onOpen: () -> Unit,
    onApprove: () -> Unit,
    onReject: () -> Unit,
) {
    var expanded by remember(sub.id) { mutableStateOf(false) }
    var confirmReject by remember(sub.id) { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        // Metadata first; the answers are read only when asked for.
        Text(
            "Submitted ${fmtDate(sub.created_at)} · via ${sub.source} · ${sub.status}",
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Medium,
        )
        TextButton(onClick = { expanded = !expanded; if (expanded) onOpen() }) {
            Text(if (expanded) INTAKE_HIDE_DETAILS else INTAKE_VIEW_DETAILS)
        }
        if (expanded) when (detail) {
            is IntakeDetail.Loaded -> SubmissionDetails(detail.answers)
            IntakeDetail.Failed -> {
                WriteError(INTAKE_DETAIL_UNAVAILABLE_MESSAGE)
                TextButton(onClick = onOpen) { Text("Try again") }
            }
            else -> MutedText(HISTORY_LOADING)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(enabled = !busy && detail is IntakeDetail.Loaded, onClick = onApprove) { Text("Approve") }
            OutlinedButton(enabled = !busy, onClick = { if (confirmReject) onReject() else confirmReject = true }) {
                Text(if (confirmReject) "Tap again to reject" else "Reject", color = MaterialTheme.colorScheme.error)
            }
        }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

@Composable
private fun SubmissionDetails(answers: Map<String, Any?>?) {
    val lines = intakeDetailLines(answers)
    // Only a LOADED detail can say it holds nothing.
    if (lines.isEmpty()) {
        MutedText(INTAKE_NO_ANSWERS)
        return
    }
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        lines.forEach { (label, value) -> DetailLine(label, value) }
    }
}

/**
 * The review lines of a submission's RAW saved answers. Reads only the display strings of
 * each known domain — never `code_system`, never a non-string value, never coerced — so a legacy
 * row with a number or object for its taxonomy still renders. TWIN: iOS `intakeDetailLines`.
 */
internal fun intakeDetailLines(answers: Map<String, Any?>?): List<Pair<String, String>> {
    if (answers == null) return emptyList()
    fun text(value: Any?): String? = (value as? String)?.takeIf { it.isNotBlank() }
    fun fields(key: String, vararg names: String): String? =
        (answers[key] as? Map<*, *>)?.let { obj -> names.mapNotNull { text(obj[it]) }.joinToString(", ") }?.ifEmpty { null }
    fun items(key: String, pick: (Map<*, *>) -> String?): String? =
        (answers[key] as? List<*>)?.mapNotNull { (it as? Map<*, *>)?.let(pick) }?.joinToString(", ")?.ifEmpty { null }
    return listOfNotNull(
        fields("demographics", "sex", "birth_date", "blood_type")?.let { "Profile" to it },
        items("conditions") { text(it["display"]) ?: text(it["label"]) }?.let { "Conditions" to it },
        items("medications") { text(it["name"]) }?.let { "Medications" to it },
        items("allergies") { text(it["substance"]) }?.let { "Allergies" to it },
        items("procedures") { text(it["name"]) }?.let { "Procedures" to it },
        items("family_history") { text(it["condition"]) }?.let { "Family history" to it },
        items("immunizations") { text(it["vaccine"]) }?.let { "Vaccines" to it },
        fields("lifestyle", "smoking", "alcohol", "exercise")?.let { "Lifestyle" to it },
        items("screeners") { text(it["key"])?.uppercase() }?.let { "Questionnaires" to it },
    )
}

@Composable
private fun DetailLine(label: String, value: String) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("$label:", style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.SemiBold)
        Text(value, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
