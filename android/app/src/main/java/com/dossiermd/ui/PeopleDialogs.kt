package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import com.dossiermd.ui.design.EditorDialog
import com.dossiermd.ui.design.EditorPresentation
import androidx.compose.foundation.shape.RoundedCornerShape
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Tone
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import com.dossiermd.data.FamilyMemberCreate
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RelationshipCreate
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.TextButton

private val SEXES = listOf("female", "male", "intersex", "unknown").map { it to it.replaceFirstChar { c -> c.uppercase() } }

/** Add a person AND relate them to an existing member in ONE POST /members (like web
 *  AddMemberDialog): [onSave] receives the body with its `relationship` already inside, so a
 *  failure saves neither. The relationship starts unselected ([UNSELECTED_RELATIONSHIP]) and
 *  "No relationship recorded" is a deliberate choice; only a validated [defaultAnchorId] is
 *  preselected, never a relationship. [title]/[submitLabel] let the family-history capture reuse
 *  this one person form. TWIN: iOS PeopleDialogs.swift AddMemberDialog. */
@Composable
internal fun AddMemberDialog(
    members: List<MemberDto>,
    defaultAnchorId: String?,
    onDismiss: () -> Unit,
    onSave: (FamilyMemberCreate) -> Unit,
    saving: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    onRetry: (() -> Unit)? = null,
    open: Boolean = true,
    onStartNewAfterReview: (() -> Unit)? = null,
    title: String = "Add a person",
    submitLabel: String? = null,
) {
    val locked = saving || write?.editsLocked == true

    // The Tree/shell scope this editor to account + unit. Connectivity never owns its fields.
    // TWIN: iOS PeopleDialogs.swift AddMemberDialog @State.
    var name by rememberSaveable { mutableStateOf("") }
    var term by rememberSaveable { mutableStateOf(UNSELECTED_RELATIONSHIP) }
    // Empty until the person picks; the roster can arrive after this form does.
    var pickedAnchor by rememberSaveable { mutableStateOf(UNSELECTED_RELATIONSHIP) }
    val anchorId = pickedAnchor.ifEmpty { initialRelationshipAnchor(defaultAnchorId, members.map { it.id }) }
    val rel = relationOption(term)
    var sex by rememberSaveable { mutableStateOf("") }
    var birthDate by rememberSaveable { mutableStateOf("") }
    var birthYear by rememberSaveable { mutableStateOf("") }
    // An explicit "nobody knows when they were born" (web BirthDateField `allowUnknown`).
    var birthUnknown by rememberSaveable { mutableStateOf(false) }
    var deceased by rememberSaveable { mutableStateOf(false) }
    var deceasedOn by rememberSaveable { mutableStateOf("") }
    var deceasedApprox by rememberSaveable { mutableStateOf(false) }
    // Cause of death — captured inline for a person added as deceased (stored as a hereditary
    // condition server-side).
    var cause by rememberSaveable { mutableStateOf("") }
    var causeHereditary by rememberSaveable { mutableStateOf(true) }
    var fullSibling by rememberSaveable { mutableStateOf(true) }
    var biological by rememberSaveable { mutableStateOf(true) }
    // One-time acknowledgment that you're recording a third party's health data (remembered
    // per-device; silent after the first add). Mirrors the web localStorage gate.
    val context = LocalContext.current
    val prefs = remember {
        context.getSharedPreferences("dossiermd_ui", android.content.Context.MODE_PRIVATE)
    }
    var managedAcked by rememberSaveable { mutableStateOf(prefs.getBoolean("managed_person_ack", false)) }
    var ackChecked by rememberSaveable { mutableStateOf(false) }
    val datesProblem = lifeDatesProblem(birthDate, birthYear, deceased, deceasedOn, deceasedApprox, today())?.message
    // Name + relationship anchor + sex + date of birth are all required (mirrors web).
    val valid = datesProblem == null && name.isNotBlank() && (members.isEmpty() || relationshipChoiceReady(term, anchorId, members.map { it.id })) &&
        sex.isNotBlank() && (birthDate.isNotBlank() || birthYear.isNotBlank() || birthUnknown) && (managedAcked || ackChecked)

    var leaving by remember { mutableStateOf(false) }
    val requestDismiss = {
        if (!saving) {
            if (write?.unconfirmed == true) leaving = true else onDismiss()
        }
    }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = {
        leaving = false; onDismiss()
    })
    if (open) EditorDialog(
        presentation = EditorPresentation.Page,
        onDismissRequest = requestDismiss,
        confirmButton = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                FormActionMessage(write?.error ?: error, networkFormBlockReason(OfflineState.offline) ?: datesProblem, onRetry = onRetry?.takeIf { write?.canRetry == true },
                    // Retry sends: offline it waits for the connection (TWIN: iOS DialogSheet `retryEnabled: !busy && blockedReason == nil`).
                    retryEnabled = !OfflineState.offline, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ if (onStartNewAfterReview != null) onStartNewAfterReview() else write.startNewAfterReview() }) else null)
                Button(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                    enabled = valid && !locked && !OfflineState.offline,
                    onClick = {
                        if (OfflineState.offline || locked || !valid) return@Button
                        // Remember the third-party acknowledgment so it's a one-time gate.
                        prefs.edit().putBoolean("managed_person_ack", true).apply()
                        managedAcked = true
                        onSave(FamilyMemberCreate(
                            display_name = name.trim(),
                            sex = sex,
                            birth_date = if (birthUnknown) null else birthDate.ifBlank { null },
                            // Year-only members carry just birth_year; an exact DOB derives it.
                            birth_year = if (birthUnknown) null else birthYear.toIntOrNull(),
                            is_deceased = deceased,
                            deceased_on = if (deceased) deceasedOn.ifBlank { null } else null,
                            deceased_on_approximate = deceased && deceasedOn.isNotBlank() && deceasedApprox,
                            cause_of_death = if (deceased) cause.trim().ifBlank { null } else null,
                            cause_of_death_hereditary = causeHereditary,
                            relationship = if (members.isEmpty()) null else
                                memberRelationship(term, anchorId, shareParents = fullSibling, biological = biological),
                        ))
                    },
                ) { Text(submitLabel ?: if (name.isBlank()) "Add person" else "Add ${name.trim().substringBefore(' ')}") }
            }
        },
        dismissButton = { TextButton(enabled = !saving, onClick = requestDismiss) { Text("Cancel") } },
        title = { Text(title) },
        text = {
            Column(
                Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                if (members.isNotEmpty()) {
                PersonFieldPair(first = {
                    SearchablePickerField("Relation", term,
                        RELATION_OPTIONS.map { it.label to it.label } + (NO_RELATIONSHIP to NO_RELATIONSHIP_LABEL),
                        enabled = !locked, placeholder = RELATIONSHIP_PLACEHOLDER,
                        onPick = {
                            term = it
                            pickedAnchor = anchorId // a change to the roster must not take back the person shown
                            relationOption(it)?.sex?.let { s -> sex = s }
                        })
                }, second = if (term == NO_RELATIONSHIP) null else ({
                    SearchablePickerField("Of", anchorId, members.sortedByDescending { it.is_self }.map { it.id to it.display_name }, enabled = !locked,
                        placeholder = RELATIONSHIP_ANCHOR_PLACEHOLDER,
                        sheetTitle = RELATIONSHIP_ANCHOR_QUESTION,
                        hints = members.filter { it.is_self }.associate { it.id to "You" },
                        leading = { GeneratedCircle(it, 32.dp) },
                        onPick = { pickedAnchor = it })
                }))
                // The preview names the relationship only once it is chosen (relationshipPreview).
                val anchor = members.find { it.id == anchorId }
                if (term == NO_RELATIONSHIP || (rel != null && anchor != null)) SectionCard("Relation", tone = Tone.TEAL) {
                    Text(relationshipPreview(name, term, anchor?.display_name.orEmpty(), anchor?.is_self == true),
                        style = MaterialTheme.typography.titleMedium)
                }
                } else MutedText("Start this family's first person record. You can add relationships after another person is added.")
                field(name, "Full name", enabled = !locked) { name = it }
                BirthDateField(birthDate, birthYear, { d, y -> birthDate = d; birthYear = y }, required = true, enabled = !locked,
                    allowUnknown = true, unknown = birthUnknown, onUnknownChange = { birthUnknown = it })
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    PillLabel("Sex at birth")
                    ChipRow(SEXES, sex, enabled = !locked) { sex = it }
                    if (members.isEmpty()) MutedText("Choose the recorded sex at birth.")
                    else if (rel?.sex != null && rel.sex == sex) MutedText("Pre-filled from the relation.")
                }
                if (members.isNotEmpty() && rel?.relation == "sibling") {
                    Column {
                        ToggleRow("Half sibling", !fullSibling, enabled = !locked) { fullSibling = !it }
                        MutedText("Shares one parent")
                    }
                }
                if (members.isNotEmpty() && (rel?.relation == "parent" || rel?.relation == "sibling")) ToggleRow("Biological relative", biological, enabled = !locked) { biological = it }
                ToggleRow("Deceased", deceased, enabled = !locked) { deceased = it }
                if (deceased) {
                    DateField("Date of passing (optional)", deceasedOn, enabled = !locked) { deceasedOn = it }
                    if (deceasedOn.isNotBlank()) {
                        ToggleRow("Approximate date", deceasedApprox, enabled = !locked) { deceasedApprox = it }
                    }
                    field(cause, "Cause of death (optional)", enabled = !locked) { cause = it }
                    MutedText(
                        "Saved as a condition on their record — one of the most valuable " +
                            "pieces of family history you can keep.",
                    )
                    if (cause.isNotBlank()) {
                        ToggleRow("Runs in the family (hereditary)", causeHereditary, enabled = !locked) {
                            causeHereditary = it
                        }
                    }
                }
                if (!managedAcked) {
                    ConsentRow(
                        "I'm recording health information about another person. I'm their parent " +
                            "or guardian, have their consent, or it's family-history information " +
                            "it's appropriate for me to keep.",
                        ackChecked, enabled = !locked,
                        modifier = Modifier.clip(ControlShape).background(MaterialTheme.colorScheme.surface)
                            .border(1.dp, MaterialTheme.colorScheme.outlineVariant, ControlShape).padding(12.dp),
                    ) { ackChecked = it }
                }
            }
        },
    )
}

/** Edit a person's demographics.
 *
 *  The SAME form as [AddMemberDialog], in the same framing: a nine-field editor does not belong in
 *  a centred dialog capped at 460dp, where half of it is behind a scroll and the save action moves
 *  as you type. Removing a person is not an edit and lives in the profile's Manage sheet. */
@Composable
fun EditMemberDialog(
    member: MemberDto,
    onDismiss: () -> Unit,
    onSave: (FamilyMemberCreate) -> Unit,
    saving: Boolean = false,
    error: String? = null,
) {
    var name by rememberSaveable(member.id) { mutableStateOf(member.display_name) }
    var sex by rememberSaveable(member.id) { mutableStateOf(member.sex ?: "unknown") }
    var birthYear by rememberSaveable(member.id) { mutableStateOf(member.birth_year?.toString() ?: "") }
    var birthDate by rememberSaveable(member.id) { mutableStateOf(member.birth_date ?: "") }
    var deceased by rememberSaveable(member.id) { mutableStateOf(member.is_deceased) }
    var deceasedOn by rememberSaveable(member.id) { mutableStateOf(member.deceased_on ?: "") }
    var deceasedApprox by rememberSaveable(member.id) { mutableStateOf(member.deceased_on_approximate) }
    var bloodType by rememberSaveable(member.id) { mutableStateOf(member.blood_type ?: "") }
    // Cause of death — captured inline when a living person is newly marked deceased, and
    // stored server-side as a (by default hereditary) condition. Only sent on that transition.
    var cause by rememberSaveable(member.id) { mutableStateOf("") }
    var causeHereditary by rememberSaveable(member.id) { mutableStateOf(true) }
    val marksNewlyDeceased = deceased && !member.is_deceased
    val datesProblem = lifeDatesProblem(birthDate, birthYear, deceased, deceasedOn, deceasedApprox, today())?.message
        ?.takeUnless { lifeDatesUnchanged(member, birthDate, birthYear, deceased, deceasedOn, deceasedApprox) }

    EditorDialog(
        presentation = EditorPresentation.Page,
        onDismissRequest = { if (!saving) onDismiss() },
        intro = "Their demographics — what the emergency card and the age on every chart read from.",
        confirmButton = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                FormActionMessage(error, if (OfflineState.offline) "Connect to update this person. Your draft is kept." else datesProblem)
                Button(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                    enabled = name.isNotBlank() && datesProblem == null && !saving && !OfflineState.offline,
                    onClick = {
                        if (saving || OfflineState.offline) return@Button
                        onSave(
                            FamilyMemberCreate(
                                display_name = name.trim(),
                                sex = sex,
                                birth_year = birthYear.trim().toIntOrNull(),
                                // The profile caller preserves this intentional precision change
                                // as an explicit PATCH null when an existing exact date is cleared.
                                birth_date = birthDate.ifBlank { null },
                                is_deceased = deceased,
                                deceased_on = if (deceased) deceasedOn.ifBlank { null } else null,
                                deceased_on_approximate = deceased && deceasedOn.isNotBlank() && deceasedApprox,
                                // "" (not null): Gson drops null fields from the PATCH body,
                                // which would make a wrong blood type impossible to clear —
                                // the server normalises blank to NULL.
                                blood_type = bloodType,
                                cause_of_death = if (marksNewlyDeceased) cause.trim().ifBlank { null } else null,
                                cause_of_death_hereditary = causeHereditary,
                            ),
                        )
                    },
                ) { Text(if (saving) "Saving…" else "Save") }
            }
        },
        dismissButton = { TextButton(enabled = !saving, onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Edit person") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                field(name, "Name", enabled = !saving) { name = it }
                PillLabel("Sex at birth")
                ChipRow(SEXES, sex, enabled = !saving) { sex = it }
                BirthDateField(birthDate, birthYear, { d, y -> birthDate = d; birthYear = y })
                MutedText("Blood type (shown on the emergency card)")
                ChipRow(
                    listOf("" to "Unknown") +
                        listOf("O+", "O−", "A+", "A−", "B+", "B−", "AB+", "AB−").map { it to it },
                    bloodType,
                ) { bloodType = it }
                ToggleRow("Deceased", deceased, enabled = !saving) { deceased = it }
                if (deceased) {
                    DateField("Date of passing (optional)", deceasedOn) { deceasedOn = it }
                    if (deceasedOn.isNotBlank()) {
                        ToggleRow("Approximate date", deceasedApprox, enabled = !saving) { deceasedApprox = it }
                    }
                    if (marksNewlyDeceased) {
                        MutedText("Their standing reminders are silenced.")
                        field(cause, "Cause of death (optional)", enabled = !saving) { cause = it }
                        MutedText(
                            "Saved as a condition on their record — one of the most valuable " +
                                "pieces of family history you can keep.",
                        )
                        if (cause.isNotBlank()) {
                            ToggleRow("Runs in the family (hereditary)", causeHereditary, enabled = !saving) {
                                causeHereditary = it
                            }
                        }
                    }
                }
            }
        },
    )
}

// From this person's viewpoint → the stored edge.
private data class RelChoice(val label: String, val type: String, val meIsFrom: Boolean, val sibling: Boolean = false)

private val REL_CHOICES = listOf(
    RelChoice("Parent", "parent", meIsFrom = false),
    RelChoice("Child", "parent", meIsFrom = true),
    RelChoice("Sibling", "sibling", meIsFrom = true, sibling = true),
    RelChoice("Partner", "partner", meIsFrom = true),
)

/** Link this person to another existing member — an editor reached from a row, so a sheet. */
@Composable
internal fun AddRelationshipDialog(
    meId: String,
    members: List<MemberDto>,
    onDismiss: () -> Unit,
    onSave: (RelationshipCreate) -> Unit,
    saving: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    onRetry: (() -> Unit)? = null,
    open: Boolean = true,
) {
    val locked = saving || write?.editsLocked == true
    val others = members.filter { it.id != meId }
    var choice by rememberSaveable(meId) { mutableStateOf("Parent") }
    var otherId by rememberSaveable(meId) { mutableStateOf(others.firstOrNull()?.id ?: "") }
    var fullSibling by rememberSaveable(meId) { mutableStateOf(true) }
    var biological by rememberSaveable(meId) { mutableStateOf(true) }
    val rc = REL_CHOICES.first { it.label == choice }
    val valid = otherId.isNotBlank()

    var leaving by remember { mutableStateOf(false) }
    val requestDismiss = {
        if (!saving) {
            if (write?.unconfirmed == true) leaving = true else onDismiss()
        }
    }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = {
        leaving = false; onDismiss()
    })
    if (open) EditorDialog(
        presentation = EditorPresentation.Sheet,
        onDismissRequest = requestDismiss,
        confirmButton = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                FormActionMessage(write?.error ?: error, networkFormBlockReason(OfflineState.offline), onRetry = onRetry?.takeIf { write?.canRetry == true },
                    retryEnabled = !OfflineState.offline, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
                Button(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                    enabled = valid && !locked && !OfflineState.offline,
                    onClick = {
                        if (locked || OfflineState.offline) return@Button
                        val from = if (rc.meIsFrom) meId else otherId
                        val to = if (rc.meIsFrom) otherId else meId
                        onSave(
                            RelationshipCreate(
                                from_member_id = from,
                                to_member_id = to,
                                relation_type = rc.type,
                                link_shared_parents = if (rc.sibling) fullSibling else true,
                                half = rc.sibling && !fullSibling,
                                biological = if (rc.type == "partner") true else biological,
                            ),
                        )
                    },
                ) { Text(if (saving) "Saving…" else "Save") }
            }
        },
        dismissButton = { TextButton(enabled = !saving, onClick = requestDismiss) { Text("Cancel") } },
        title = { Text("Add relationship") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText("This person is the…")
                ChipRow(REL_CHOICES.map { it.label to it.label }, choice, enabled = !locked) { choice = it }
                MutedText("…of")
                if (others.isEmpty()) {
                    MutedText("No other people to link to yet.")
                } else {
                    ChipRow(others.map { it.id to it.display_name }, otherId, enabled = !locked) { otherId = it }
                }
                if (rc.sibling) ToggleRow("Full sibling (share parents)", fullSibling, enabled = !locked) { fullSibling = it }
                if (rc.type == "parent" || rc.sibling) ToggleRow("Biological relative", biological, enabled = !locked) { biological = it }
            }
        },
    )
}

/** Compact paired fields at normal size; enlarged text gets the full dialog width. */
@Composable
private fun PersonFieldPair(first: @Composable () -> Unit, second: (@Composable () -> Unit)?) {
    if (LocalDensity.current.fontScale > 1.3f) {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) { first(); second?.invoke() }
    } else {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Box(Modifier.weight(1f)) { first() }
            if (second != null) Box(Modifier.weight(1f)) { second() }
        }
    }
}
