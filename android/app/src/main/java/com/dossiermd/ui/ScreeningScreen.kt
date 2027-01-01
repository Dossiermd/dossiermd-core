package com.dossiermd.ui

import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.Button
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import com.dossiermd.ui.design.SectionReadError
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventCreate
import com.dossiermd.data.Session
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.theme.Tone

/**
 * Screening & prevention planner (mirrors the web ScreeningPage): which routine
 * screenings apply to this person by age/sex, what's done/due/overdue, and one-tap
 * scheduling. Matching is client-side over decrypted events + hereditary risk —
 * no Tier-0 screening kind, no server plan endpoint.
 */
@Composable
fun ScreeningScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)

    val members by featureLoad(session, emptyList(), fid) { repo.api.members(fid) }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val memberList = members?.getOrNull().orEmpty()
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId
        ?: memberList.firstOrNull()?.id

    if (memberId == null) {
        ScreenColumn("Screening", eyebrow = "Records") {
            ListState(members, empty = "Add a person first.") { SectionLoading() }
        }
        return
    }
    val member = memberList.firstOrNull { it.id == memberId }

    var refresh by remember { mutableStateOf(0) }
    var showDetails by remember { mutableStateOf(false) }
    // The row a user tapped. A row used to flip the disclosure open and reveal a SECOND list of
    // the same screenings, which is where the Schedule button lived — one concept drawn twice.
    var selectedKey by remember { mutableStateOf<String?>(null) }
    var scheduling by remember { mutableStateOf<ScreeningDef?>(null) }
    val events by featureLoad(session, emptyList(), memberId to refresh) { repo.api.events(fid, memberId, start = SCREENING_EVENTS_START) }
    val hereditary by featureLoad(session, listOf("family_history"), memberId to refresh) { repo.api.hereditaryRisk(fid, memberId) }

    ScreenColumn("Screening", eyebrow = "Records", intro = "Recall intervals and what is due next.") {
        if (member == null) {
            // The member id can come from `session.selfMemberId` while the ROSTER read
            // FAILED, in which case this spun for ever waiting for a read that already
            // finished (states-v01). A failed read is not a slow one.
            if (members?.isFailure == true) {
                SectionReadError(
                    "Couldn't load this person's details.",
                    onRetry = { refresh++ },
                )
            } else {
                SectionLoading()
            }
            return@ScreenColumn
        }
        // An empty appointment list is valid input: preventive recommendations still apply.
        // A FAILED read is not an empty one, and neither failure below may reach the plan.
        if (events == null) SectionLoading()
        else if (events?.isFailure == true) {
            // Was "Couldn't load — pull again later.", which named a pull-to-refresh gesture
            // this screen does not have (states-05).
            SectionReadError(
                if (member.is_deceased) "Couldn't load this person's appointments, so past screenings can't be shown."
                else "Couldn't load this person's appointments, so what is due can't be worked out.",
                onRetry = { refresh++ },
            )
        } else if (member.is_deceased) {
            // Family history only tightens a plan, and someone who has died has none.
            // Past checks come from the whole catalogue, the ones tied to a condition included.
            val past = screeningPlan(member, events?.getOrThrow().orEmpty(), emptyList(), today(), SCREENINGS)
                .filter { it.state == ScreeningState.PAST }
            MutedText(hasDiedLine(member.display_name))
            SectionCard("Past screenings") {
                if (past.isEmpty()) MutedText(NO_PAST_SCREENINGS)
                past.forEach { ScreeningRowItem(it, editable = false) {} }
            }
        } else if (!session.flag("family_history")) {
            MutedText("The screening plan needs available family history before intervals can be shown.")
        } else if (hereditary?.isFailure == true) {
            // states-07, and the most dangerous instance of the coerced-empty-list shape in
            // the app. `hereditary?.getOrNull().orEmpty()` fed a FAILED read into
            // screeningPlan as "no family history", which silently downgrades a
            // first-degree family history to the ordinary-population recall interval — and
            // then states that interval as a recommendation. Withhold the plan instead: a
            // screen with no advice is recoverable, wrong advice is not.
            SectionReadError(
                "Couldn't load this person's family history. The screening plan is withheld " +
                    "rather than shown, because without it the intervals would read as though " +
                    "there were no family history.",
                onRetry = { refresh++ },
            )
        } else if (hereditary == null) {
            SectionLoading()
        } else {
            val list = events?.getOrThrow().orEmpty()
            val today = today()
            val plan = screeningPlan(
                member, list, hereditary?.getOrThrow().orEmpty(), today, GENERAL_SCREENINGS,
            )
            val applicable = plan.filter { it.state != ScreeningState.NOT_APPLICABLE }
            val rest = plan.filter { it.state == ScreeningState.NOT_APPLICABLE }

            RecordListBody(
                screeningRecordSections(applicable) { status ->
                    selectedKey = if (selectedKey == status.def.key) null else status.def.key
                },
            )
            applicable.firstOrNull { it.def.key == selectedKey }?.let { chosen ->
                SectionCard(chosen.def.label) {
                    ScreeningRowItem(chosen, editable) { scheduling = chosen.def }
                }
            }
            TextButton(onClick = { showDetails = !showDetails }) {
                Text(if (showDetails) "Hide screening details" else "Details & scheduling")
            }
            if (showDetails || applicable.isEmpty()) {
            SectionCard("Suggested for ${member.display_name}") {
                if (applicable.isEmpty()) {
                    MutedText(
                        "No routine screenings suggested at this age — add a date of birth " +
                            "and sex so the planner knows what applies.",
                    )
                }
                MedicalDisclaimer(
                    "Typical programme ages and intervals — your local programme (and your own " +
                        "history) may differ. Timing decisions belong with you and your clinician.",
                )
            }

            if (rest.isNotEmpty()) {
                SectionCard("Not currently suggested") {
                    rest.forEach { p ->
                        Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                            Text(p.def.label, style = MaterialTheme.typography.bodyMedium)
                            MutedText(
                                listOf(
                                    when (p.def.sex) {
                                        "female" -> "Women"
                                        "male" -> "Men"
                                        else -> "Everyone"
                                    },
                                    p.def.maxAge?.let { "ages ${p.def.minAge}–$it" }
                                        ?: "ages ${p.def.minAge}+",
                                ).joinToString(" · "),
                            )
                        }
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    }
                }
            }
            }
        }
    }

    SCREENINGS.forEach { def -> androidx.compose.runtime.key(fid, memberId, def.key) {
        val scheduleWrite = rememberCreateFormWrite(repo, fid, listOf(session.me.id, memberId, def.key))
        if (scheduling?.key == def.key || scheduleWrite.snapshot != null) {
        // One Idempotency-Key per open dialog (rememberCreateKey): a retry replays, never duplicates.
        ScheduleScreeningDialog(def, open = scheduling?.key == def.key, onDismiss = { if (!scheduleWrite.busy) scheduling = null },
            busy = scheduleWrite.busy, error = scheduleWrite.error, write = scheduleWrite, onConfirm = { date ->
                scheduleWrite.runKeyed(repo, fid, memberId, "events",
                        EventCreate(
                            member_id = memberId,
                            event_type = "screening",
                            screening_key = def.key,
                            title = def.label,
                            scheduled_for = date,
                            reminder_days_before = 30,
                            recurrence_interval =
                                if (def.intervalYears > 0) def.intervalYears else null,
                            recurrence_unit = if (def.intervalYears > 0) "year" else null,
                        ),
                    write = { frozen -> repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) }, onSuccess = { scheduling = null; refresh++ })
            })
    } } }
}

private fun screeningStateLabel(state: ScreeningState): String = when (state) {
    ScreeningState.OVERDUE -> "Overdue"
    ScreeningState.DUE -> "Due"
    ScreeningState.SCHEDULED -> "Scheduled"
    ScreeningState.DONE -> "Up to date"
    ScreeningState.PAST -> "Done"
    ScreeningState.NO_RECORD -> "Nothing recorded"
    ScreeningState.NOT_APPLICABLE -> ""
}

/** One coverage row: label + description + status line + a Schedule button when there is
 *  something to book. Shared by the Screening screen AND the condition hub's annual-review card
 *  (one concept, one component). TWIN: web `ScreeningRow`. */
@Composable
fun ScreeningRowItem(p: ScreeningStatus, editable: Boolean, onSchedule: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 6.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(p.def.label, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
            MutedText(p.def.description)
            MutedText(
                listOfNotNull(
                    screeningStateLabel(p.state),
                    p.lastDone?.let { "last done ${fmtDate(it)}" },
                    p.nextDue?.let { "next suggested ${fmtDate(it)}" },
                    p.scheduledFor?.let { "booked for ${fmtDate(it)}" },
                ).joinToString(" · "),
            )
            p.hereditaryNote?.let { MutedText(it) }
        }
        // NO_RECORD is offered too: dropping "Due" removed a claim we could not support, not the
        // invitation to book one.
        if (editable && (
                p.state == ScreeningState.DUE || p.state == ScreeningState.OVERDUE ||
                    p.state == ScreeningState.NO_RECORD
                )
        ) {
            TextButton(onClick = onSchedule) { Text("Schedule") }
        }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

/** Date-picker dialog that schedules a recurring screening event. Shared by the Screening
 *  screen + the condition hub. `onConfirm(date)` receives a validated (today-or-later) date.
 *  TWIN: web `ScheduleScreeningDialog`. */
@Composable
internal fun ScheduleScreeningDialog(def: ScreeningDef, onDismiss: () -> Unit, busy: Boolean = false, error: String? = null, write: FormWriteState? = null, open: Boolean = true, onConfirm: (String) -> Unit) {
    val locked = busy || write?.editsLocked == true
    var date by remember(def) { mutableStateOf("") }
    var leaving by remember { mutableStateOf(false) }
    val dismiss = { if (!busy) { if (write?.unconfirmed == true) leaving = true else onDismiss() } }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = { leaving = false; onDismiss() })
    if (open) FormSheet(
        write = write, busy = busy, onDiscard = { date = "" },
        onDismissRequest = dismiss,
        confirmButton = {
            Button(
                // No past dates — a past "scheduled" event never counts as booked cover (the
                // twins filter scheduled_for >= today), so it would be a silent no-op.
                enabled = !locked && date.isNotBlank() && date >= today(),
                onClick = { onConfirm(date) },
            ) { Text("Schedule") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = dismiss) { Text("Cancel") } },
        title = { Text("Schedule ${def.label.lowercase()}") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                FormActionMessage(write?.error ?: error, onRetry = if (write?.canRetry == true) ({ write.retry() }) else null, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
                MutedText(
                    "Adds a calendar event with a 30-day reminder" +
                        if (def.intervalYears > 0) {
                            " that repeats every " +
                                (if (def.intervalYears == 1) "year." else "${def.intervalYears} years.")
                        } else {
                            " (a one-off)."
                        },
                )
                DateField("Date", date, enabled = !locked) { if (!locked) date = it }
            }
        },
    )
}

internal fun screeningRecordSections(plan: List<ScreeningStatus>, onOpen: (ScreeningStatus) -> Unit): List<RecordSection> =
    // A recall DERIVED from a recorded date keeps its prominence at the top; one we have no
    // record of either way sits below it rather than borrowing its urgency.
    listOf("Due" to setOf(ScreeningState.DUE, ScreeningState.OVERDUE),
        "Nothing recorded" to setOf(ScreeningState.NO_RECORD),
        "Scheduled" to setOf(ScreeningState.SCHEDULED), "Up to date" to setOf(ScreeningState.DONE))
        .mapNotNull { (label, states) ->
            val rows = plan.filter { it.state in states }.sortedBy { if (it.state == ScreeningState.OVERDUE) 0 else 1 }
            if (rows.isEmpty()) null else RecordSection(label, rows.map { p ->
                RecordRow(p.def.label,
                    listOfNotNull(p.lastDone?.let { "Last ${fmtDate(it)}" },
                        p.nextDue?.let { "Next ${fmtDate(it)}" }, p.scheduledFor?.let { "Booked ${fmtDate(it)}" })
                        .joinToString(" · ").ifBlank { p.def.description },
                    if (p.state == ScreeningState.NO_RECORD) {
                        RowTrail.Chevron
                    } else {
                        RowTrail.Tag(screeningStateLabel(p.state), when (p.state) {
                            ScreeningState.OVERDUE -> Tone.CLAY
                            ScreeningState.DUE -> Tone.OCHRE
                            ScreeningState.DONE -> Tone.SAGE
                            else -> Tone.MUTED
                        })
                    }, onClick = { onOpen(p) })
            })
        }
