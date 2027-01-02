package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ModalBottomSheet
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.UndoHost
import com.dossiermd.ui.design.WriteError
import java.time.Instant

/** The due-dose sheet's surface, for tests. */
internal const val DUE_DOSE_SHEET_TAG = "due-dose-sheet"

/** A person whose due doses a tapped notification asks for. [tapped] is what the tap set; the shell
 *  moves it to [open] once the app is unlocked, and Today opens the sheet for it. */
object PendingDose {
    var tapped by mutableStateOf<String?>(null)
    var open by mutableStateOf<String?>(null)
    fun clear() { tapped = null; open = null }
}

/** What the sheet is for: [item], a "Due now" row, or every dose [memberId] has a reminder for. Each
 *  tap is its own target, so one that lands while the sheet is open reads again. */
internal class DueDoseTarget(val memberId: String, val item: SupplementOut? = null)

/** One dose to log, and the reminder it answers (none before it has gone out). */
internal data class DueDose(val item: SupplementOut, val note: NotificationOut?) {
    val key: String get() = note?.id ?: item.id

    /** What logging it at [now] records: the reminder it answers, and the reminder's own day once
     *  that day is over, when the time it was taken isn't known unless [time] says. */
    fun intake(now: Instant, time: String? = null, dose: String? = null): SupplementIntakeCreate {
        val lateDay = lateDoseDay(item, note?.due_on, now)
        return SupplementIntakeCreate(
            taken_on = lateDay,
            dose = dose?.trim()?.takeIf { it.isNotEmpty() && it != doseLine(item).orEmpty() },
            taken_at = if (time != null) takenAt(time, lateDay, now) else if (lateDay == null) now.toString() else null,
            reminder_time = note?.scheduled_time,
            reminder_on = note?.due_on,
        )
    }
}

internal fun isDoseReminder(n: NotificationOut): Boolean =
    n.kind == "reminder" && n.event_type == "supplement" && !n.supplement_id.isNullOrBlank()

/** The doses [memberId]'s reminders in [notes] ask for, earliest first.
 *  TWIN: iOS Screens/DueDoseSheet.swift `dueDoses`. */
internal fun dueDoses(memberId: String, items: List<SupplementOut>, notes: Collection<NotificationOut>): List<DueDose> {
    val byId = items.filter { it.member_id == memberId }.associateBy { it.id }
    return notes.filter { isDoseReminder(it) && it.member_id == memberId }
        .mapNotNull { note -> byId[note.supplement_id]?.let { DueDose(it, note) } }
        .sortedWith(compareBy({ it.note?.due_on.orEmpty() }, { it.note?.scheduled_time.orEmpty() }, { it.item.name.lowercase() }))
}

/** The reminder a dose of [item] taken now answers: today's earliest open one.
 *  TWIN: web lib/dueDose.ts `openReminder`, iOS Screens/DueDoseSheet.swift. */
internal fun openReminder(item: SupplementOut, doses: List<DueDose>, now: Instant): NotificationOut? =
    doses.firstOrNull { it.item.id == item.id && lateDoseDay(item, it.note?.due_on, now) == null }?.note

/** Only the server can say which reminders are open: a saved copy may ask for a dose already taken. */
private suspend fun readDueDoses(repo: DossierMDRepository, familyId: String, memberId: String): List<DueDose> {
    val queued = repo.offlineQueue()?.snapshot().orEmpty()
    val notes = fromServer { repo.api.notifications(familyId) }.filter { isDoseReminder(it) && it.member_id == memberId }
    val open = notes - com.dossiermd.notify.coveredDoseReminders(repo, familyId, notes, queued, Instant.now())
    if (open.isEmpty()) return emptyList()
    return dueDoses(memberId, fromServer { repo.api.supplements(familyId, memberId) }, open)
}

/**
 * Logs a dose that is due, from any "Due now" row of its item or a tapped dose reminder. Opening it
 * logs nothing: "Taken now", a different time or amount, "Remind me in an hour", "Skip this dose", or the
 * item's own page.
 * Several due doses are listed first, each with its own "Taken". Every dose goes through [doseLog],
 * so it has the same five seconds of Undo and the same double-dose guard as the row's circle.
 *
 * Twins: web `components/SupplementReminderDialog.tsx`, iOS `Screens/DueDoseSheet.swift`.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun DueDoseSheet(
    repo: DossierMDRepository,
    session: Session,
    doseLog: DoseLogState,
    target: DueDoseTarget,
    today: String,
    /** Whose dose it is, when it isn't the signed-in person's. */
    memberName: String?,
    onOpenItem: (SupplementOut) -> Unit,
    onDismiss: () -> Unit,
    /** The sentence to leave on the page after "Remind me in an hour". */
    onSnoozed: (String) -> Unit,
    /** Today's rows of the target's item once none is left to log, empty while one is, and null while
     *  that isn't known: the last answer then stands, so a failed read never offers a taken dose again. */
    answeredRows: List<RegimenDoseRow>? = null,
    /** Whether the dose can be logged for this person here: nothing is, until that is known. */
    person: ReadFact<Unit> = ReadFact.Known(Unit),
    onRetryPerson: () -> Unit = {},
) {
    val familyId = session.activeFamilyId
    val lastAnswered = remember(target) { arrayOf(emptyList<RegimenDoseRow>()) }
    if (answeredRows != null) lastAnswered[0] = answeredRows
    val nothingLeft = lastAnswered[0]
    var retry by remember { mutableStateOf(0) }
    val read by load(listOf(familyId, target, retry, doseLog.settledWrites)) {
        doseLog.settledWrites to readDueDoses(repo, familyId, target.memberId)
    }
    // The last list that landed: a dose still due must not leave the sheet because a later read failed.
    var kept by remember(target) { mutableStateOf<Pair<Int, List<DueDose>>?>(null) }
    LaunchedEffect(read) { read?.getOrNull()?.let { kept = it } }
    val landed = read?.getOrNull() ?: kept
    val listed = landed?.second
    var logged by remember(target) { mutableStateOf(emptyMap<String, DueDose>()) }
    var skipped by remember(target) { mutableStateOf(emptySet<String>()) }
    var picked by remember(target) { mutableStateOf<DueDose?>(null) }
    // A logged dose leaves the reminders; its row stays, so what was just done can be seen. Undone or
    // refused, it is free again and still listed by a read that began after the last settle.
    fun answered(due: DueDose) = due.key in logged && (doseLog.blockedFor(due.item.id) ||
        landed?.first != doseLog.settledWrites || listed.orEmpty().none { it.key == due.key })
    val doses = (logged.values + listed.orEmpty().filter { it.key !in logged })
        .sortedWith(compareBy({ it.note?.due_on.orEmpty() }, { it.note?.scheduled_time.orEmpty() }, { it.item.name.lowercase() }))
    val single = target.item?.let { item -> DueDose(item, listed?.let { openReminder(item, it, Instant.now()) }) }
        ?: picked ?: doses.singleOrNull()?.takeIf { logged.isEmpty() }

    fun log(all: List<DueDose>, bodies: Map<String, SupplementIntakeCreate>, now: Instant): Boolean {
        val byItem = all.groupBy { it.item.id }.values
        return doseLog.defer(byItem.map { it.first().item to it.size }, now.toString()) { item, index ->
            bodies[byItem.first { it.first().item.id == item.id }[index].key]
        }
    }

    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(
            Modifier
                .fillMaxWidth()
                .testTag(DUE_DOSE_SHEET_TAG)
                .verticalScroll(rememberScrollState())
                .navigationBarsPadding()
                .padding(start = 20.dp, end = 20.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            val whose = memberName?.let { "For $it" }
            when {
                target.item != null && nothingLeft.isNotEmpty() -> {
                    SheetTitle(target.item.name)
                    if (target.item.exclude_from_processing) MutedText("Kept private")
                    whose?.let { Text(it, style = MaterialTheme.typography.labelLarge) }
                    nothingLeft.forEach { MutedText(listOf(it.status, it.time).filter(String::isNotBlank).joinToString(" · ")) }
                    MutedText("Nothing left to log today.")
                    Button(onClick = onDismiss, modifier = Modifier.fillMaxWidth()) { Text("Close") }
                    TextButton(onClick = { onOpenItem(target.item) }) { Text("Open ${target.item.name}") }
                }
                single != null -> OneDueDose(
                    repo, familyId, single, today, whose,
                    blocked = doseLog.blockedFor(single.item.id),
                    person = person,
                    onRetryPerson = onRetryPerson,
                    onLog = { body, now ->
                        log(listOf(single), mapOf(single.key to body), now).also { armed ->
                            if (armed && picked != null) {
                                logged = logged + (single.key to single)
                                skipped = if (body.status == "skipped") skipped + single.key else skipped - single.key
                                picked = null
                            }
                            else if (armed) onDismiss()
                        }
                    },
                    onOpenItem = { onOpenItem(single.item) },
                    onBack = if (picked != null) ({ picked = null }) else null,
                    onSnoozed = { message ->
                        if (picked != null) { picked = null; retry++ } else { onSnoozed(message); onDismiss() }
                    },
                )
                read == null && doses.isEmpty() -> SectionLoading()
                read?.isFailure == true && doses.isEmpty() ->
                    SectionReadError("Couldn't check which doses are due.", onRetry = { retry++ })
                doses.isEmpty() -> {
                    SheetTitle("Nothing left to log")
                    MutedText("This dose is already logged, or its reminder has ended.")
                    Button(onClick = onDismiss, modifier = Modifier.fillMaxWidth()) { Text("Close") }
                }
                else -> {
                    val left = doses.filterNot(::answered)
                    SheetTitle(when (left.size) { 0 -> if (skipped.isEmpty()) "All marked taken" else "Nothing left to log"; 1 -> "1 dose due"; else -> "${left.size} doses due" })
                    whose?.let { Text(it, style = MaterialTheme.typography.labelLarge) }
                    if (read?.isFailure == true) SectionReadError("Couldn't check which doses are due.", onRetry = { retry++ })
                    doses.forEach { due ->
                        val name = dueDoseName(due.item, session.selfMemberId)
                        val answered = answered(due)
                        RowItem(
                            name,
                            listOfNotNull(doseLine(due.item), dueAt(due.note, today)).joinToString(" · "),
                            onClick = if (answered) null else ({ picked = due }),
                            trailing = {
                                if (answered) MutedText(if (due.key in skipped) "Skipped" else "Marked taken")
                                else OutlinedButton(
                                    enabled = !doseLog.blockedFor(due.item.id),
                                    onClick = {
                                        val now = Instant.now()
                                        if (log(listOf(due), mapOf(due.key to due.intake(now)), now)) { logged = logged + (due.key to due); skipped = skipped - due.key }
                                    },
                                    modifier = Modifier.semantics { contentDescription = "Taken · $name" },
                                ) { Text("Taken") }
                            },
                        )
                    }
                    val ready = left.filterNot { doseLog.blockedFor(it.item.id) }
                    if (ready.size > 1) Button(
                        onClick = {
                            val now = Instant.now()
                            if (log(ready, ready.associate { it.key to it.intake(now) }, now)) {
                                logged = logged + ready.associateBy { it.key }
                                skipped = skipped - ready.map { it.key }.toSet()
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Mark all ${ready.size} taken") }
                    if (left.isEmpty()) Button(onClick = onDismiss, modifier = Modifier.fillMaxWidth()) { Text("Done") }
                }
            }
            doseLog.RetainedDoses(target.memberId)
            // The page behind shows the same bar; this one is what can be reached over the sheet.
            UndoHost(doseLog.undo, doseLog.commitScope)
        }
    }
}

/** One due dose and what can be done about it. */
@Composable
private fun OneDueDose(
    repo: DossierMDRepository,
    familyId: String,
    due: DueDose,
    today: String,
    whose: String?,
    blocked: Boolean,
    person: ReadFact<Unit>,
    onRetryPerson: () -> Unit,
    onLog: (SupplementIntakeCreate, Instant) -> Boolean,
    onOpenItem: () -> Unit,
    onBack: (() -> Unit)?,
    onSnoozed: (String) -> Unit,
) {
    val item = due.item
    val held = blocked || person !is ReadFact.Known
    val context = LocalContext.current
    val snooze = rememberFormWrite(due.key)
    // By item: the reminder landing after the sheet opened must not close a form being filled in.
    var adjusting by remember(item.id) { mutableStateOf(false) }
    var dose by remember(item.id) { mutableStateOf(doseLine(item).orEmpty()) }
    var time by remember(item.id) { mutableStateOf(nowClock()) }
    var problem by remember(item.id) { mutableStateOf<String?>(null) }

    SheetTitle(item.name)
    if (item.exclude_from_processing) MutedText("Kept private")
    whose?.let { Text(it, style = MaterialTheme.typography.labelLarge) }
    // One line from the start: the reminder's time landing must not move the buttons under a finger.
    val dueLine = dueAt(due.note, today) ?: "Due today".takeIf { item.target_per_day != null && isDueToday(item, today) }
    listOfNotNull(dueLine, supplementSummary(item).takeIf { it.isNotBlank() }).forEach { MutedText(it) }
    item.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }

    fun submit(body: SupplementIntakeCreate, now: Instant) {
        problem = body.taken_at?.let { quickDoseTimeProblem(it, now) }
            ?: if (onLog(body, now)) null else "${item.name} was just logged. Check today's doses before logging it again."
    }

    if (adjusting) {
        OutlinedTextField(dose, { dose = it }, label = { Text("Dose taken") }, singleLine = true, modifier = Modifier.fillMaxWidth())
        TimeField("Time taken", time) { time = it; problem = null }
        problem?.let { WriteError(it) }
        Button(onClick = { val now = Instant.now(); submit(due.intake(now, time, dose), now) }, enabled = !held && time.isNotBlank(),
            modifier = Modifier.fillMaxWidth()) { Text("Log dose") }
        TextButton(onClick = { adjusting = false; problem = null }) { Text("Back") }
        return
    }
    if (person is ReadFact.Unavailable) SectionReadError("Couldn't check whose dose this is.", onRetry = onRetryPerson)
    else if (person is ReadFact.Pending) MutedText("Checking whose dose this is…")
    if (blocked) MutedText(QUICK_DOSE_JUST_LOGGED)
    problem?.let { WriteError(it) }
    snooze.error?.let { WriteError(it) }
    Button(onClick = { val now = Instant.now(); submit(due.intake(now), now) }, enabled = !held && !snooze.busy,
        modifier = Modifier.fillMaxWidth()) { Text("Taken now") }
    OutlinedButton(onClick = { adjusting = true }, enabled = !held && !snooze.busy, modifier = Modifier.fillMaxWidth()) {
        Text("Taken earlier, or a different dose")
    }
    due.note?.let { note ->
        OutlinedButton(
            enabled = !held && !snooze.busy,
            onClick = {
                snooze.run("Could not set the reminder. Try again.",
                    write = { snoozeReminder(context, repo, familyId, note) },
                    onSuccess = { onSnoozed("You'll be reminded about ${item.name} in an hour.") })
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text(if (snooze.busy) "Saving…" else "Remind me in an hour") }
    }
    OutlinedButton(onClick = { val now = Instant.now(); submit(due.intake(now).copy(status = "skipped"), now) },
        enabled = !held && !snooze.busy, modifier = Modifier.fillMaxWidth()) { Text("Skip this dose") }
    TextButton(onClick = onOpenItem) { Text("Open ${item.name}") }
    onBack?.let { TextButton(onClick = it) { Text("Back to the list") } }
}

/** Hides a reminder for an hour, on this phone too, so its notice alerts again when it returns. */
internal suspend fun snoozeReminder(context: android.content.Context, repo: DossierMDRepository, familyId: String, note: NotificationOut) {
    val response = repo.api.snoozeNotification(familyId, note.id, 60)
    if (!response.isSuccessful) throw retrofit2.HttpException(response)
    com.dossiermd.notify.Reminders.snoozed(context, repo, note)
}

/** Another person's private item keeps its neutral name until its own row is opened. */
private fun dueDoseName(item: SupplementOut, selfMemberId: String?): String =
    if (aggregateRegimenVisible(item, selfMemberId, unlocked = true, countsOnly = false)) item.name
    else regimenVocabulary(item.kind).reminder

/** "Due 08:00", with its day once that is not today's. */
private fun dueAt(note: NotificationOut?, today: String): String? = note?.let {
    val day = it.due_on?.takeIf { day -> day != today }?.let(::fmtDate)
    listOfNotNull("Due", day, it.scheduled_time?.takeIf(String::isNotEmpty)?.let { time -> fmtTime(time) })
        .takeIf { words -> words.size > 1 }?.joinToString(" ")
}

@Composable
private fun SheetTitle(text: String) = Text(
    text,
    style = MaterialTheme.typography.headlineSmall,
    fontWeight = FontWeight.SemiBold,
    modifier = Modifier.semantics { heading() },
)
