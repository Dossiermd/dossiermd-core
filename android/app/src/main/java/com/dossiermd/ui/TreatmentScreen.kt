package com.dossiermd.ui

import android.widget.Toast
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.NotificationAdd
import androidx.compose.material.icons.outlined.NotificationsActive
import androidx.compose.material.icons.outlined.Vaccines
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.key
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.TreatmentCycleCreate
import com.dossiermd.data.TreatmentCycleOut
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.Switch
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.launch
import java.time.LocalDate
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.sectionReadError
import com.dossiermd.ui.design.OutlinedTextField

// Treatment-cycle math — the "C3D8 of FOLFOX" computation. TWIN: web/src/lib/treatment.ts and
// iOS Screens/TreatmentScreen.swift (cycleStatus, cycleStartDate, nextInfusion, cycleSchedule,
// courseProgress + STATUSES). The schedule is Tier-0, so all of this is pure client math over
// plaintext dates/lengths; the regimen name is Tier-1 and only ever shown from the decrypted
// record, never in a reminder's notification text. Whole-day arithmetic on LocalDate is
// inherently DST-safe (no wall-clock time), matching the web's UTC-noon anchoring.
//
// [nextInfusion] is deliberately a MIRROR of the server's app/services/treatment.py
// next_infusion, not the definition: the server owns when a reminder actually fires (so three
// clients can't drift on the rule that tells a chemo patient when to turn up), and this copy
// exists so the UI can SHOW the next treatment day without a round trip.

val TREATMENT_STATUSES = listOf("active", "completed", "paused", "stopped")

val TREATMENT_STATUS_LABEL = mapOf(
    "active" to "Active",
    "completed" to "Completed",
    "paused" to "Paused",
    "stopped" to "Stopped",
)

/** Statuses that mean the course is over — grouped together and collapsed in the UI. */
val TREATMENT_FINISHED_STATUSES = setOf("completed", "stopped")

/** How many cycles a schedule lists for a regimen with no planned count. TWIN: web. */
const val OPEN_ENDED_CYCLES = 12

/**
 * Defensive ceiling on a displayed cycle number. The API now bounds started_on, but a row
 * stored before that could hold 0001-01-01, which rendered as "C739853D1" — a nonsense label
 * that also broke the row layout. TWIN: web MAX_CYCLE_NUMBER.
 */
const val MAX_CYCLE_NUMBER = 999

// Whole-day count "today − start" reuses the shared DST-safe [daysBetween] (CycleScreen.kt);
// its (a, b) argument order is a − b, so we call daysBetween(today, start). TWIN: web daysBetween.

data class CycleStatus(
    val cycle: Int,
    val day: Int,
    val label: String,
    val complete: Boolean,
    val notStarted: Boolean,
)

/**
 * Current cycle + day for a treatment, given today's local date. Cycle 1 Day 1 is the start
 * date. Clamps to [cyclesPlanned] when set — once complete, reports the final day of the last
 * cycle and complete=true. TWIN: web cycleStatus.
 */
fun cycleStatus(
    startedOn: String,
    cycleLengthDays: Int,
    cyclesPlanned: Int?,
    todayIso: String,
): CycleStatus {
    val len = maxOf(1, cycleLengthDays)
    val dayIndex = daysBetween(todayIso, startedOn) // today − start; 0 on the start date
    if (dayIndex < 0) {
        return CycleStatus(1, 1, "C1D1", complete = false, notStarted = true)
    }
    var cycle = dayIndex / len + 1
    var day = dayIndex % len + 1
    var complete = false
    if (cyclesPlanned != null && cycle > cyclesPlanned) {
        cycle = cyclesPlanned
        day = len
        complete = true
    }
    cycle = minOf(cycle, MAX_CYCLE_NUMBER)
    return CycleStatus(cycle, day, "C${cycle}D${day}", complete, notStarted = false)
}

/** The next infusion day and how much of the course is still ahead of it. TWIN: web NextInfusion. */
data class NextInfusion(
    val on: String,
    val cycle: Int,
    val remaining: Int?,
    val until: String?,
)

/**
 * The next infusion day on or after [todayIso], or null once the planned course is over.
 * MIRRORS app/services/treatment.py next_infusion. Today counts when today IS an infusion day,
 * so opening the app on treatment morning says "today", not "in 14 days". TWIN: web nextInfusion.
 */
fun nextInfusion(
    startedOn: String,
    cycleLengthDays: Int,
    cyclesPlanned: Int?,
    todayIso: String,
): NextInfusion? {
    val len = maxOf(1, cycleLengthDays)
    val elapsed = daysBetween(todayIso, startedOn) // today − start
    var cycle: Int
    if (elapsed < 0) {
        cycle = 1 // the course has not begun; its real first day is still ahead
    } else {
        cycle = elapsed / len + 1
        if (elapsed % len != 0) cycle += 1 // past this cycle's infusion day → the next one
    }
    if (cyclesPlanned != null && cycle > cyclesPlanned) return null
    return NextInfusion(
        on = cycleStartDate(startedOn, len, cycle),
        cycle = cycle,
        remaining = cyclesPlanned?.let { it - cycle + 1 },
        until = cyclesPlanned?.let { cycleStartDate(startedOn, len, it) },
    )
}

/** One row of the cycle-by-cycle plan. TWIN: web ScheduleRow. */
data class ScheduleRow(
    val cycle: Int,
    val firstDay: String,
    val lastDay: String,
    val state: String, // done | current | upcoming
)

/**
 * The cycle-by-cycle plan — what the offline archive viewer has always shown and the live app
 * never did. An open-ended regimen lists its first [OPEN_ENDED_CYCLES]. TWIN: web cycleSchedule.
 */
fun cycleSchedule(
    startedOn: String,
    cycleLengthDays: Int,
    cyclesPlanned: Int?,
    todayIso: String,
): List<ScheduleRow> {
    val len = maxOf(1, cycleLengthDays)
    val count = minOf(cyclesPlanned ?: OPEN_ENDED_CYCLES, MAX_CYCLE_NUMBER)
    return (1..count).map { cycle ->
        val firstDay = cycleStartDate(startedOn, len, cycle)
        val nextFirst = cycleStartDate(startedOn, len, cycle + 1)
        val lastDay = cycleStartDate(nextFirst, 1, 0)
        val state = when {
            todayIso < firstDay -> "upcoming"
            todayIso > lastDay -> "done"
            else -> "current"
        }
        ScheduleRow(cycle, firstDay, lastDay, state)
    }
}

/**
 * How far through the planned course, 0..1. Null for an open-ended regimen — there is no
 * finish line to draw a bar against, and inventing one would be a lie about the treatment.
 * TWIN: web courseProgress.
 */
fun courseProgress(
    startedOn: String,
    cycleLengthDays: Int,
    cyclesPlanned: Int?,
    todayIso: String,
): Float? {
    val planned = cyclesPlanned ?: return null
    val total = planned * maxOf(1, cycleLengthDays)
    if (total <= 0) return null
    val elapsed = daysBetween(todayIso, startedOn)
    return (elapsed.toFloat() / total).coerceIn(0f, 1f)
}

/** "today" / "tomorrow" / "in 5 days" — the shape a patient actually thinks in. TWIN: web. */
fun relativeDay(iso: String, todayIso: String): String {
    val days = daysBetween(iso, todayIso)
    return when {
        days <= 0 -> "today"
        days == 1 -> "tomorrow"
        else -> "in $days days"
    }
}

/** The date of day 1 of a given (1-based) cycle — used to schedule infusion reminders.
 *  TWIN: web cycleStartDate. */
fun cycleStartDate(startIso: String, cycleLengthDays: Int, cycle: Int): String = runCatching {
    LocalDate.parse(startIso.take(10))
        .plusDays(((cycle - 1).toLong() * maxOf(1, cycleLengthDays)))
        .toString()
}.getOrDefault(startIso.take(10))

/**
 * Treatment cycles — chemo / biologics / infusion regimens tracked by cycle ("C3D8 of
 * FOLFOX"). The regimen name is encrypted; the schedule is plaintext, so the current
 * cycle/day is computed on-device and infusion reminders are ordinary recurring calendar
 * events. Side-effects are logged as Episodes; injection sites as doses. Person-scoped via
 * the top-bar person switcher ([ActivePerson]).
 */
@Composable
fun TreatmentScreen(repo: DossierMDRepository, session: Session, todayDate: java.time.LocalDate = java.time.LocalDate.now(displayZone())) {
    androidx.compose.runtime.key(session.me.id, session.activeFamilyId, ActivePerson.memberId ?: session.selfMemberId) {
        TreatmentContent(repo, session, todayDate)
    }
}

@Composable
private fun TreatmentContent(repo: DossierMDRepository, session: Session, todayDate: LocalDate) {
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    val scope = rememberCoroutineScope()
    val context = LocalContext.current

    var refresh by remember { mutableStateOf(0) }
    var addOpen by remember { mutableStateOf(false) }
    var editing by remember { mutableStateOf<TreatmentCycleOut?>(null) }
    var confirmDelete by remember { mutableStateOf<TreatmentCycleOut?>(null) }

    val members by androidx.compose.runtime.key(fid) { load(fid to MembersRefresh.version) { repo.api.members(fid) } }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()
    val memberId = ActivePerson.memberId ?: session.selfMemberId
        ?: memberList.firstOrNull { it.is_self }?.id ?: memberList.firstOrNull()?.id
    val person = memberList.firstOrNull { it.id == memberId }

    if (!session.flag("treatments")) {
        // Reachable regardless of the flag (a treatment/appointment reminder row opens this
        // screen directly) — matches Supplements/Medications' own flag-off empty state rather
        // than a bespoke "unavailable for this person" that isn't about the person at all.
        com.dossiermd.ui.design.DossierScreen { MutedText("This feature is hidden.") }
        return
    }
    if (members?.isSuccess != true || person == null || person.linked_unit_name != null) {
        ScreenColumn("Treatment cycles", eyebrow = "Track · Regimen") {
            if (members?.isSuccess != true) ListState(members, empty = "No people available.") { }
            else MutedText("Treatment cycles are unavailable for this person.")
        }
        return
    }
    var mutationMessage by remember(memberId) { mutableStateOf<String?>(null) }
    var mutationError by remember(memberId) { mutableStateOf<String?>(null) }
    var mutationBusy by remember(memberId) { mutableStateOf(false) }
    val createMemory = rememberCreateFormMemory(repo, fid, memberId.orEmpty())
    val createWrite = rememberCreateFormWrite(repo, fid, memberId.orEmpty(), memory = createMemory)
    val formWrite = rememberFormWrite(listOf(fid, memberId, editing?.id, confirmDelete?.id))
    val cycles by androidx.compose.runtime.key(fid, memberId) { load(Triple(fid, memberId, refresh)) {
        if (memberId == null) emptyList() else repo.api.treatmentCycles(fid, memberId)
    } }
    val now = todayDate.toString()

    // Arming/disarming is a SERVER call: the anchor maths (which cycle is next), the
    // one-series-per-cycle rule and the cancel-on-stop rule all live in the backend. This
    // screen used to compose the recurring event itself, anchored at cycle 1 — which for a
    // mid-course regimen produced a series in the past and a calendar of overdue treatment
    // days.
    fun toggleInfusionReminders(c: TreatmentCycleOut) {
        if (mutationBusy || formWrite.busy) return
        mutationBusy = true
        scope.launch {
            val armed = c.reminders_event_id != null
            runCatching {
                if (armed) repo.api.disarmTreatmentReminders(fid, c.id)
                else repo.api.armTreatmentReminders(fid, c.id)
            }.onSuccess {
                refresh++
                mutationMessage = if (armed) "Reminders turned off" else "Infusion-day reminders on"
                mutationError = null
            }.onFailure { e ->
                mutationError = (e as? retrofit2.HttpException)?.let { httpDetail(it) }
                    ?: friendlyWriteError(e, "Could not change the reminders.")
            }
            mutationBusy = false
        }
    }

    fun markCompleted(c: TreatmentCycleOut) {
        if (mutationBusy || formWrite.busy) return
        mutationBusy = true
        scope.launch {
            runCatching {
                repo.api.updateTreatmentCycle(
                    fid,
                    c.id,
                    completedTreatmentBody(c),
                )
            }.onSuccess { refresh++ }
                .onFailure { mutationError = friendlyWriteError(it, "Could not complete treatment.") }
            mutationBusy = false
        }
    }

    ScreenColumn("Treatment cycles", eyebrow = "Track · Regimen",
        intro = "Cycle-based regimens for ${person.display_name}.") {
        mutationError?.let { WriteError(it) }
        mutationMessage?.let { MutedText(it) }



        // One primary action, drawn after the Current card — or as the empty state's action, since a
        // person with no cycles yet has no other way to add their first.
        val addTreatment: (@Composable () -> Unit)? = if (memberId != null && editable) ({
            Button(enabled = !mutationBusy && !formWrite.busy, onClick = { formWrite.clear(); addOpen = true }, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
                Text("Add treatment")
            }
        }) else null

        ListState(
            cycles,
            empty = "",
            emptyContent = {
                BlurredPreview(
                    icon = Icons.Outlined.Vaccines,
                    title = "No treatments tracked",
                    description = "Track a cycle-based regimen — its start, cycle length and " +
                        "number of cycles — to see the current cycle and day, and get " +
                        "infusion-day reminders.",
                    sample = SampleKind.LIST,
                    action = addTreatment,
                )
            },
            onRetry = { refresh++ },
        ) { list ->
            // The server already orders active-first; grouping here makes that visible and
            // lets a long history collapse instead of burying the regimen the person is on.
            val live = list.filter { it.status == "active" || it.status == "paused" }
            val finished = list.filter { it.status in TREATMENT_FINISHED_STATUSES }

            if (live.isNotEmpty()) {
                SectionCard("Current") {
                    live.forEachIndexed { i, c ->
                        CycleRow(c, now, editable && !mutationBusy && !formWrite.busy, ::toggleInfusionReminders, ::markCompleted,
                            onEdit = { formWrite.clear(); editing = c }, onRemove = { formWrite.clear(); confirmDelete = c })
                        if (i != live.lastIndex) {
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        }
                    }
                }
            }

            addTreatment?.invoke()

            if (finished.isNotEmpty()) {
                SectionCard("Finished") {
                    ExpandSection("${finished.size} past ${if (finished.size == 1) "regimen" else "regimens"}") {
                        finished.forEachIndexed { i, c ->
                            CycleRow(c, now, editable && !mutationBusy && !formWrite.busy, ::toggleInfusionReminders, ::markCompleted,
                                onEdit = { formWrite.clear(); editing = c }, onRemove = { formWrite.clear(); confirmDelete = c })
                            if (i != finished.lastIndex) {
                                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            }
                        }
                    }
                }
            }
        }

        MedicalDisclaimer(
            "Log treatment side-effects as Episodes and injection sites as doses. This tracker " +
                "is for organisation, not medical advice.",
        )
    }

    // TWIN: web CycleDialog / iOS CycleDialog retain Add independently of Edit.
    if (memberId != null) {
        CycleDialog(
            existing = null, error = createWrite.error, busy = createWrite.busy,
            createWrite = createWrite, visible = addOpen, memory = createMemory,
            defaultPrivate = session.usage?.default_private,
            onDismiss = { if (!createWrite.busy) addOpen = false },
            onSave = { body ->
                createWrite.runKeyed(repo, fid, memberId, "treatment-cycles", body.copy(member_id = memberId),
                    write = { frozen -> repo.api.createTreatmentCycle(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { createMemory.clearForm(); addOpen = false; refresh++ })
            },
        )
        editing?.let { target ->
            key(target.id) {
                CycleDialog(
                    existing = target, error = formWrite.error, busy = formWrite.busy,
                    onDismiss = { if (!formWrite.busy) editing = null },
                    onSave = { body ->
                        formWrite.run("Could not save treatment.",
                            write = { repo.api.updateTreatmentCycle(fid, target.id, body.copy(member_id = target.member_id)) },
                            onSuccess = { editing = null; refresh++ })
                    },
                )
            }
        }
    }

    confirmDelete?.let { c ->
        com.dossiermd.ui.design.FormDialog(
            onDismissRequest = { if (!formWrite.busy) confirmDelete = null },
            confirmButton = {
                TextButton(enabled = !formWrite.busy, onClick = {
                    formWrite.run("Could not remove treatment.",
                        write = { repo.api.deleteTreatmentCycle(fid, c.id) },
                        onSuccess = { confirmDelete = null; refresh++ })
                }) { Text(if (formWrite.busy) "Removing…" else "Remove", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(enabled = !formWrite.busy, onClick = { confirmDelete = null }) { Text("Cancel") } },
            title = { Text("Remove this treatment?") },
            text = { Column(Modifier.verticalScroll(rememberScrollState())) {
                MutedText("${c.regimen} will be removed.")
                formWrite.error?.let { WriteError(it) }
            } },
        )
    }
}

/**
 * One regimen row: identity + the NEXT treatment day (the single most useful fact, and the one
 * this screen never showed), a course-progress bar, the cycle schedule, and a reminder TOGGLE
 * that is visible for every status — a stopped treatment's reminders used to be impossible to
 * turn off from here. TWIN: web CycleRow in pages/TreatmentsPage.tsx.
 */
@Composable
private fun CycleRow(
    c: TreatmentCycleOut,
    now: String,
    editable: Boolean,
    onToggleReminders: (TreatmentCycleOut) -> Unit,
    onMarkCompleted: (TreatmentCycleOut) -> Unit,
    onEdit: () -> Unit,
    onRemove: () -> Unit,
) {
    val st = cycleStatus(c.started_on, c.cycle_length_days, c.cycles_planned, now)
    val active = c.status == "active"
    val next = if (active) {
        nextInfusion(c.started_on, c.cycle_length_days, c.cycles_planned, now)
    } else {
        null
    }
    val progress = if (active) {
        courseProgress(c.started_on, c.cycle_length_days, c.cycles_planned, now)
    } else {
        null
    }
    val armed = c.reminders_event_id != null

    Column(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(
                    c.regimen,
                    style = MaterialTheme.typography.bodyLarge,
                    fontWeight = FontWeight.SemiBold,
                )
                @OptIn(ExperimentalLayoutApi::class)
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Pill(TREATMENT_STATUS_LABEL[c.status] ?: c.status, Tone.MUTED)
                    if (c.exclude_from_processing) Pill("Private", Tone.MUTED)
                    if (active && !st.complete && !st.notStarted) {
                        Pill(
                            st.label + (c.cycles_planned?.let { " · cycle ${st.cycle}/$it" } ?: ""),
                            Tone.TEAL,
                        )
                    }
                    if (st.complete) Pill("Course complete", Tone.SAGE)
                }
                if (next != null) {
                    Text(
                        "Next treatment ${relativeDay(next.on, now)} · ${fmtDate(next.on)} · cycle ${next.cycle}",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.Medium,
                    )
                }
                if (active && st.complete && editable) {
                    TextButton(onClick = { onMarkCompleted(c) }) { Text("Mark as completed") }
                }
                if (progress != null) {
                    LinearProgressIndicator(
                        progress = { progress },
                        drawStopIndicator = {},
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 4.dp)
                            .semantics {
                                contentDescription =
                                    "Course progress: ${(progress * 100).toInt()} percent"
                            },
                    )
                }
                MutedText(
                    listOfNotNull(
                        "${c.cycle_length_days}-day cycles" +
                            (c.cycles_planned?.let { " × $it" } ?: " · ongoing"),
                        "Started ${fmtDate(c.started_on)}",
                        if (st.notStarted) "Starts in the future" else null,
                        if (armed) "Reminders on" else null,
                    ).joinToString(" · "),
                )
                c.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
            }
            if (editable) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                // Shown whenever there is something to DO: arm an active regimen, or turn off
                // a live series. A finished course has neither. (Before the fix this was
                // `active`-only, so a stopped treatment's reminders could never be cleared.)
                if (armed || active) {
                IconButton(onClick = { onToggleReminders(c) }) {
                    Icon(
                        if (armed) Icons.Outlined.NotificationsActive else Icons.Outlined.NotificationAdd,
                        contentDescription = if (armed) {
                            "Turn off infusion reminders for ${c.regimen}"
                        } else {
                            "Add infusion reminders for ${c.regimen}"
                        },
                        tint = if (armed) {
                            MaterialTheme.colorScheme.primary
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                    )
                }
                }
                IconButton(onClick = onEdit) {
                    Icon(Icons.Outlined.Edit, contentDescription = "Edit ${c.regimen}")
                }
                IconButton(onClick = onRemove) {
                    Icon(Icons.Outlined.Delete, contentDescription = "Remove ${c.regimen}")
                }
            }
        }

        var scheduleOpen by remember(c.id) { mutableStateOf(active) }
        TextButton(
            onClick = { scheduleOpen = !scheduleOpen },
            contentPadding = PaddingValues(0.dp),
        ) { Text(if (scheduleOpen) "Hide cycle schedule" else "Cycle schedule") }
        if (scheduleOpen) {
            if (LocalDensity.current.fontScale < 1.6f) {
                Row(
                    Modifier.fillMaxWidth().padding(bottom = 2.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text("Cycle", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(0.6f))
                    Text("Start", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1.2f))
                    Text("End", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1.2f))
                    Text("Status", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(0.9f))
                }
            }
            cycleSchedule(c.started_on, c.cycle_length_days, c.cycles_planned, now).forEach { r ->
                val stateLabel = when (r.state) { "current" -> "Now"; "done" -> "Done"; else -> "Upcoming" }
                if (LocalDensity.current.fontScale >= 1.6f) {
                    Column(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            Text("Cycle ${r.cycle}", fontWeight = FontWeight.SemiBold)
                            Text(stateLabel)
                        }
                        MutedText("${fmtDate(r.firstDay)} – ${fmtDate(r.lastDay)}")
                    }
                } else {
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 2.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        "C${r.cycle}",
                        style = MaterialTheme.typography.bodySmall,
                        fontWeight = if (r.state == "current") FontWeight.SemiBold else FontWeight.Normal,
                        modifier = Modifier.weight(0.6f),
                    )
                    ScheduleCell(fmtDate(r.firstDay), Modifier.weight(1.2f))
                    ScheduleCell(fmtDate(r.lastDay), Modifier.weight(1.2f))
                    ScheduleCell(
                        when (r.state) {
                            "current" -> "Now"
                            "done" -> "Done"
                            else -> "Upcoming"
                        },
                        Modifier.weight(0.9f),
                    )
                }
                            }
            }
            if (c.cycles_planned == null) {
                MutedText("No planned number of cycles, so the first $OPEN_ENDED_CYCLES are shown.")
            }
        }
    }
}

@Composable
private fun CycleDialog(
    existing: TreatmentCycleOut?,
    error: String? = null,
    busy: Boolean = false,
    onDismiss: () -> Unit,
    onSave: (TreatmentCycleCreate) -> Unit,
    createWrite: FormWriteState? = null,
    visible: Boolean = true,
    memory: CreateFormMemory? = null,
    defaultPrivate: Boolean? = null,
) {
    var regimen by rememberField(memory, "regimen") { existing?.regimen ?: "" }
    var startedOn by rememberField(memory, "startedOn") { existing?.started_on ?: today() }
    var cycleLength by rememberField(memory, "cycleLength") { (existing?.cycle_length_days ?: 21).toString() }
    var cyclesPlanned by rememberField(memory, "cyclesPlanned") { existing?.cycles_planned?.toString() ?: "" }
    var status by rememberField(memory, "status") { existing?.status ?: "active" }
    var notes by rememberField(memory, "notes") { existing?.notes ?: "" }
    // Null until the person chooses: a new treatment then follows the family's "Private by default",
    // shown on while that is not known. An "off" nobody chose is left out of the save, so an
    // out-of-date answer can't make it shared. TWIN: web CycleDialog / iOS CycleDialog.
    var chosenPrivacy by rememberField(memory, "keepPrivate") { existing?.exclude_from_processing }
    // While a save has no confirmed answer the form shows what that save sent.
    val keepPrivate = createWrite?.sentPrivacy ?: chosenPrivacy ?: defaultPrivate ?: true
    val valid = regimen.trim().isNotBlank() && startedOn.isNotBlank() &&
        (cycleLength.toIntOrNull() ?: 0) >= 1

    // On UPDATE the server pops empty notes, so "" (not null) clears it.
    fun optNotes(): String? = notes.trim().ifBlank { if (existing != null) "" else null }

    val locked = createWrite?.editsLocked ?: busy
    val close = leaveGuard(createWrite, busy = busy, onDismiss = onDismiss)
    if (visible) FormSheet(
        write = createWrite, page = true, busy = busy, onDiscard = { memory?.resetFields() },
        onDismissRequest = close,
        confirmButton = {
            Button(
                enabled = valid && !locked,
                onClick = {
                    onSave(
                        TreatmentCycleCreate(
                            member_id = existing?.member_id ?: "",
                            regimen = regimen.trim(),
                            started_on = startedOn,
                            cycle_length_days = maxOf(1, cycleLength.toIntOrNull() ?: 1),
                            cycles_planned = cyclesPlanned.trim().toIntOrNull()?.coerceIn(1, 99),
                            status = status,
                            notes = optNotes(),
                            exclude_from_processing = chosenPrivacy ?: true.takeIf { keepPrivate },
                        ),
                    )
                },
            ) { Text(if (busy) "Saving…" else if (existing != null) "Save changes" else "Add treatment") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text(if (existing != null) "Edit treatment" else "Add a treatment") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FormActionMessage(error = error, blockedReason = if (createWrite != null) networkFormBlockReason(OfflineState.offline) else null,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } }, retryEnabled = !busy,
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                MutedText(
                    "The regimen name is encrypted and never appears in a reminder. The schedule " +
                        "drives the cycle/day display.",
                )
                OutlinedTextField(
                    enabled = !locked,
                    value = regimen,
                    onValueChange = { regimen = it },
                    label = { Text("Regimen") },
                    placeholder = { Text("e.g. FOLFOX, R-CHOP, Humira") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                if (locked) MutedText("Started on: ${fmtDate(startedOn)}")
                else DateField("Started on", startedOn) { startedOn = it }
                NumberField(cycleLength, "Cycle length (days)", enabled = !locked) { cycleLength = it }
                NumberField(cyclesPlanned, "Cycles planned (optional — blank = ongoing)", enabled = !locked) {
                    cyclesPlanned = it
                }
                MutedText("Status")
                if (locked) MutedText(TREATMENT_STATUS_LABEL[status] ?: status)
                else ChipRow(
                    TREATMENT_STATUSES.map { it to (TREATMENT_STATUS_LABEL[it] ?: it) },
                    status,
                ) { status = it }
                OutlinedTextField(
                    enabled = !locked,
                    value = notes,
                    onValueChange = { notes = it },
                    label = { Text("Notes (optional)") },
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text("Keep private", style = MaterialTheme.typography.bodyMedium)
                        MutedText(
                            "Leave this regimen out of shared reports and summaries. It stays " +
                                "visible to you here.",
                        )
                    }
                    Switch(
                        enabled = !locked,
                        checked = keepPrivate,
                        onCheckedChange = { chosenPrivacy = it },
                        modifier = Modifier.semantics { contentDescription = "Keep private" },
                    )
                }
            }
        },
    )
}

/** A muted schedule-table cell. [MutedText] takes no Modifier by design, and the schedule
 *  needs column weights, so this is the one place that needs its own cell. */
@Composable
private fun ScheduleCell(text: String, modifier: Modifier = Modifier) {
    Text(
        text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = modifier,
    )
}

/** A numeric OutlinedTextField (digits only). */
@Composable
private fun NumberField(value: String, label: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    OutlinedTextField(
        enabled = enabled,
        value = value,
        onValueChange = { s -> onChange(s.filter { it.isDigit() }) },
        label = { Text(label) },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth(),
    )
}

// --- Person-page section (compact summary) -----------------------------------

/**
 * Compact treatment-cycle summary on the person page — active regimens with their current
 * cycle/day and next infusion date, plus the most recent finished course so a completed
 * treatment doesn't vanish from the profile entirely. Read-only; the editor lives on the
 * Treatments screen. TWIN: web components/TreatmentsCard.tsx.
 */
@Composable
fun TreatmentsPersonSection(repo: DossierMDRepository, fid: String, memberId: String) {
    var refresh by remember(memberId) { mutableStateOf(0) }
    val cycles by load(memberId to refresh) { repo.api.treatmentCycles(fid, memberId) }
    // The section hides itself for a person with no courses, so a failed read may not look like that.
    if (cycles?.isFailure == true) {
        SectionCard("Treatment cycles") {
            SectionReadError(sectionReadError("this person's treatment cycles"), onRetry = { refresh++ })
        }
        return
    }
    // Read-safe: the failure returned above.
    val rows = cycles?.getOrNull().orEmpty()
    val active = rows.filter { it.status == "active" }
    // Finished courses used to be invisible here: the section returned early unless something
    // was active, so a person's whole treatment history disappeared from their profile.
    val lastFinished = rows.firstOrNull { it.status in TREATMENT_FINISHED_STATUSES }
    if (active.isEmpty() && lastFinished == null) return
    val now = today()

    SectionCard("Treatment cycles") {
        active.forEach { c ->
            val st = cycleStatus(c.started_on, c.cycle_length_days, c.cycles_planned, now)
            val next = nextInfusion(c.started_on, c.cycle_length_days, c.cycles_planned, now)
            Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(
                        Icons.Outlined.Vaccines,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(16.dp),
                    )
                    Text(
                        c.regimen,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.weight(1f),
                    )
                    when {
                        st.complete -> MutedText("Course complete")
                        st.notStarted -> MutedText("Starts soon")
                        else -> Pill(st.label, Tone.TEAL)
                    }
                }
                if (next != null && !st.complete) {
                    MutedText("Next treatment ${fmtDate(next.on)}")
                }
            }
        }
        if (active.isEmpty() && lastFinished != null) {
            MutedText(
                "Last treatment: ${lastFinished.regimen} · " +
                    if (lastFinished.status == "completed") "completed" else "stopped",
            )
        }
    }
}
