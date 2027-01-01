package com.dossiermd.ui

import com.dossiermd.ui.design.OutlinedButton
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError

/** The reminders that are events, with the type each one opens the event form on. */
internal enum class ReminderKind(val eventType: String) {
    APPOINTMENT("appointment"), MEASUREMENT("measurement"), SLEEP("sleep"), CUSTOM("other")
}

@Composable
private fun Choice(label: String, hint: String?, enabled: Boolean = true, onClick: () -> Unit) {
    OutlinedButton(onClick = onClick, enabled = enabled, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
        Column(Modifier.fillMaxWidth()) {
            Text(label)
            hint?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
    }
}

/** "Add reminder": what is it for? A medication's or supplement's reminders live in its own
 *  schedule, so that choice opens its editor and never makes an event.
 *  TWIN: web/src/components/AddReminderDialog.tsx ↔ iOS Screens/AddReminderDialog.swift. */
@Composable
internal fun AddReminderDialog(
    repo: DossierMDRepository,
    session: Session,
    members: List<MemberDto>,
    defaultMemberId: String?,
    onAuthorizationError: (Throwable) -> Boolean,
    onEvent: (memberId: String, kind: ReminderKind) -> Unit,
    onRegimenSaved: () -> Unit,
    onDismiss: () -> Unit,
) {
    val fid = session.activeFamilyId
    var memberId by remember { mutableStateOf(defaultMemberId ?: members.firstOrNull()?.id.orEmpty()) }
    // "medication" or "supplement" while the person picks which one.
    var choosing by remember { mutableStateOf<String?>(null) }
    var adding by remember { mutableStateOf(false) }
    var editing by remember { mutableStateOf<SupplementOut?>(null) }
    val known = memberId.isNotBlank()
    val name = members.firstOrNull { it.id == memberId }?.display_name

    editing?.let { item ->
        RegimenEditor(repo, session, "reminder", item, { id -> members.firstOrNull { it.id == id }?.display_name }, onAuthorizationError, onDismiss = onDismiss, onSaved = onRegimenSaved, person = members.firstOrNull { it.id == item.member_id })
        return
    }
    val kind = choosing
    if (adding && kind != null) {
        AddSupplementDialog(
            repo = repo,
            familyId = fid,
            memberId = memberId,
            members = members,
            onMemberChange = { memberId = it },
            kind = kind,
            defaultPrivate = session.usage?.default_private,
            onAuthorizationError = onAuthorizationError,
            onDismiss = onDismiss,
            onSaved = { onRegimenSaved() },
        )
        return
    }
    FormSheet(
        onDismissRequest = onDismiss,
        confirmButton = { OutlinedButton(onClick = onDismiss) { Text("Cancel") } },
        dismissButton = if (kind != null) ({ TextButton(onClick = { choosing = null }) { Text("Back") } }) else null,
        title = { Text(if (kind != null) "Which $kind?" else "Add a reminder") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (kind != null) {
                    MutedText("Reminders follow the $kind’s own schedule." + if (name != null) " These are $name’s." else "")
                    var retry by remember { mutableStateOf(0) }
                    val read by load(listOf(fid, memberId, retry, "reminder-$kind")) {
                        calendarOwnedRequest(onAuthorizationError) {
                            repo.api.supplements(fid, memberId, includeInactive = true, kind = kind).filter { it.active }
                        }
                    }
                    read.let { result ->
                        val items = result?.getOrNull()
                        when {
                            result == null -> MutedText("Loading ${kind}s…")
                            items == null -> {
                                WriteError("Couldn’t load ${kind}s.")
                                TextButton(onClick = { retry++ }) { Text("Try again") }
                            }
                            items.isEmpty() -> MutedText("No ${kind}s yet.")
                            else -> items.forEach { item ->
                                Choice(item.name, describeSchedule(scheduleOf(item, today()), ::fmtTime)) { editing = item }
                            }
                        }
                    }
                    Choice("Add $kind", null) { adding = true }
                } else {
                    MutedText("Person")
                    ChipRow(personOptions(members), memberId) { memberId = it }
                    DeceasedNotice(members.firstOrNull { it.id == memberId }, DECEASED_NO_REMINDERS)
                    MutedText("What is it for?")
                    if (session.flag("medications")) Choice("Medication", "Set when each dose is due", known) { choosing = "medication" }
                    if (session.flag("supplements")) Choice("Supplement", "Set when to take it", known) { choosing = "supplement" }
                    Choice("Appointment", "A visit, test or vaccination", known) { onEvent(memberId, ReminderKind.APPOINTMENT) }
                    Choice("Measurement", "Log a reading, such as weight", known) { onEvent(memberId, ReminderKind.MEASUREMENT) }
                    if (session.flag("sleep")) Choice("Sleep", "Log how you slept", known) { onEvent(memberId, ReminderKind.SLEEP) }
                    Choice("Custom", "Anything else, in your own words", known) { onEvent(memberId, ReminderKind.CUSTOM) }
                }
            }
        },
    )
}
