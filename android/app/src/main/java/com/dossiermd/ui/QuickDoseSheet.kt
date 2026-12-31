package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ModalBottomSheet
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.WriteError
import java.time.LocalDate

/**
 * Quick add → "Dose": log a dose of something the person already tracks, against the regimen
 * (so it counts toward adherence), instead of the free-text ad-hoc dose logger.
 *
 * Twins: web `components/QuickDoseDialog.tsx`, iOS `Screens/QuickDoseSheet.swift` — same rows,
 * order, status strings and links. [quickDoseRows] is pinned by QuickDoseRowsTest (iOS:
 * QuickDoseRowsTests.swift).
 *
 * On Android it is the "Dose" quick-add target's form: the "＋" sheet, Search's "Log a dose" and
 * Today's quick-log tile all land on the regimen screen, whose `ConsumeQuickAdd("dose")` opens
 * this over its own checklist — one registry, one consumer (`ui/QuickAddTargets.kt`). Its write
 * goes through that screen's ONE dose state ([DoseLogState.defer]), so a dose already in
 * the undo window or on the wire cannot be logged twice from here, and through
 * `repo.logSupplementIntake`, so it queues offline like every other quick-log.
 */

/** The sheet's surface, for the shell tests that follow "＋ → Dose" to it. */
internal const val QUICK_DOSE_SHEET_TAG = "quick-dose-sheet"

/** One row of the sheet: a tracked item and how today is going for it. */
data class QuickDoseRow(val supplement: SupplementOut, val status: String)

/** The rows the sheet offers: active items only (a stopped item or a finished course is not
 *  something you take today), medications before supplements, each by name ignoring case.
 *
 *  [taken] is each item's doses on its own day as the CHECKLIST counts them — a landed intakes
 *  read ([dosesOnScheduleDay]) plus the queued ones ([regimenQueuedCounts]); an id it lacks has
 *  none. Null while that count is unknown (the read failed, is pending, or began before the last
 *  settled dose): a due item then says "Might already be taken", the checklist's words, never
 *  "0 of N". NEVER the list's own `doses_today`: an offline list is the vault's copy, which holds
 *  no queued dose, so a dose just saved offline read "0 of 1" and was offered again. */
fun quickDoseRows(items: List<SupplementOut>, todayIso: String, taken: Map<String, Int>?,
    skipped: Map<String, Int> = emptyMap()): List<QuickDoseRow> =
    items.filter { it.active && !it.course_complete }
        .sortedWith(
            compareBy<SupplementOut> { if (it.kind == "medication") 0 else 1 }
                .thenBy(String.CASE_INSENSITIVE_ORDER) { it.name },
        )
        .map { QuickDoseRow(it, quickDoseStatus(it, todayIso, taken?.let { counts -> counts[it.id] ?: 0 }, skipped[it.id] ?: 0)) }

/** What a row says when a dose of its item is in the shared dose state's undo window, on the wire,
 *  or logged and not yet re-read ([DoseLogState.blockedFor]) — it is not offered again then. */
const val QUICK_DOSE_JUST_LOGGED = "Just logged"

/** What a due row says while today's count is unknown — the checklist's words
 *  ([regimenDoseRows]'s unknown-count status). */
const val QUICK_DOSE_COUNT_UNKNOWN = "Might already be taken"

/** "1 of 2 today" on a dose day ("0 of 1 today · 1 skipped" once one is skipped), "Not due today" on a day the schedule skips (on its own local
 *  day — [isDueToday]), "As needed" for an item with no schedule, and [QUICK_DOSE_COUNT_UNKNOWN]
 *  for a due item whose count ([taken], null) is unknown. */
private fun quickDoseStatus(s: SupplementOut, todayIso: String, taken: Int?, skipped: Int): String {
    val schedule = scheduleOf(s, todayIso)
    return when {
        schedule.pattern == "as_needed" -> "As needed"
        !isDueToday(s, todayIso) -> "Not due today"
        taken == null -> QUICK_DOSE_COUNT_UNKNOWN
        else -> "$taken of ${s.target_per_day ?: schedule.slots.size} today${skippedSuffix(skipped)}"
    }
}

/** An intakes read and the [DoseLogState.settledWrites] it began at: it shows no dose settled
 *  after that, so it is today's count only while no settle has happened since. */
private data class TimedIntakes(val begunAt: Int, val intakes: List<SupplementIntakeOut>)

/** The day a dose taken at [takenAtIso] is filed under (its `taken_on`): the schedule's OWN day
 * — a zoned schedule's local date at that instant, the day its reminders are keyed
 *  on — else [localDate], the day picked in the account's zone. The same rule as [isDueToday]; a
 *  dose stamped on another day leaves that day's reminder unsatisfied. */
internal fun quickDoseDay(s: SupplementOut, takenAtIso: String, localDate: String): String {
    val at = runCatching { java.time.Instant.parse(takenAtIso) }.getOrNull() ?: return localDate
    // The one day rule, shared with every checklist's count (RegimenPresentation.kt).
    return scheduleDayOf(s, localDate, at)
}

/** Why a dose at [takenAtIso] can't be logged, or null: the Date field stops at today but the
 *  Time field doesn't, so 23:00 could be picked at 10:00. Twins: web QuickDoseDialog's submit
 *  guard, iOS `quickDoseTimeProblem` — the same words. */
fun quickDoseTimeProblem(takenAtIso: String, now: java.time.Instant = java.time.Instant.now()): String? {
    val at = runCatching { java.time.Instant.parse(takenAtIso) }.getOrNull() ?: return null
    return if (at.isAfter(now)) "A dose can't be logged in the future." else null
}

/**
 * The tracked-dose sheet. It opens on [defaultMemberId] (the scoped person, else the header's
 * active one); with 2+ people in [members] (local people only) a "Person" picker switches to
 * someone else and reloads their list (web `MemberSelect`, iOS "Person" picker). Pick an item,
 * adjust the dose or time if needed, then "Log dose". [onAddNew] ("medication" | "supplement",
 * the chosen person) goes to that person's add form; each link shows only while [session] shows
 * that page (the `medications` / `supplements` flag), as on iOS and web — and so does each kind's
 * list.
 *
 * [read] lists a person's items; [readIntakes] reads their intakes over a `taken_on` window (the
 * host wraps both so a rejected session reaches its access page). A dose is written by [doseLog]'s
 * own keyed sender, as one frozen attempt with this form's body. Each row's "n of t today" is counted the checklist's way — this sheet's own
 * intakes read (through [doseLog], keyed on its settles, so its answer also releases a settled
 * dose's guard) on each item's own day, plus the queued doses in [pendingWrites] — and only while
 * that read began after the last settle; never the list's `doses_today`. Local validation
 * keeps the form open. A valid save joins the checklist's immediate completion and five-second
 * Undo transaction; the repository then captures durably and sends independently. A lost answer
 * keeps the attempt held, with Retry here ([DoseLogState.RetainedDoses]); later server refusals
 * stay visible with Retry/Discard actions.

 */
@OptIn(ExperimentalMaterial3Api::class, androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
internal fun QuickDoseSheet(
    session: Session,
    defaultMemberId: String,
    members: List<MemberDto>,
    doseLog: DoseLogState,
    pendingWrites: List<OfflineQueue.PendingWrite>,
    day: LocalDate,
    read: suspend (memberId: String) -> List<SupplementOut>,
    readIntakes: suspend (memberId: String, window: Pair<LocalDate, LocalDate>) -> List<SupplementIntakeOut>,
    onDismiss: () -> Unit,
    onAddNew: (kind: String, memberId: String) -> Unit,
    repo: com.dossiermd.data.DossierMDRepository? = null,
) {
    val focusHandoff = LocalFocusHandoff.current
    val familyId = session.activeFamilyId
    val todayIso = day.toString()
    var chosen by remember { mutableStateOf(defaultMemberId) }
    // The chosen person — kept while the roster is empty, else the first person once the roster
    // shows the choice isn't in this family (the iOS sheet's rule).
    val subject = if (members.isEmpty() || members.any { it.id == chosen }) chosen else members.first().id
    val memberName = members.firstOrNull { it.id == subject }?.display_name
    val medicationsOn = session.flag("medications")
    val supplementsOn = session.flag("supplements")
    var retry by remember { mutableStateOf(0) }
    // Keyed on the person: a switch shows the loader, never the previous person's list for a
    // moment (a row picked from it would log against the wrong person).
    val items by key(subject) {
        load(listOf(familyId, subject, retry, SupplementsRefresh.version)) {
            read(subject).filter { if (it.kind == "medication") medicationsOn else supplementsOn }
        }
    }
    val itemList = items?.getOrNull()
    // Each item's OWN day (doseReadWindow), as the checklist reads it.
    val window = doseReadWindow(itemList.orEmpty().filter { it.active && !it.course_complete }, day)
    // Through the dose state (its answer releases a settled dose's guard), and re-read on each
    // settle: a count that began before a dose settled does not hold that dose.
    val intakesRead by key(subject) {
        load(listOf(familyId, subject, retry, SupplementsRefresh.version, doseLog.settledWrites, window)) {
            val begunAt = doseLog.settledWrites
            TimedIntakes(begunAt, doseLog.readIntakes(subject) { readIntakes(subject, window) })
        }
    }
    val landed = intakesRead?.getOrNull()?.takeIf { it.begunAt == doseLog.settledWrites }?.intakes
    val projection = remember(familyId, session.me.id, subject, window) {
        com.dossiermd.data.offline.PendingProjection<SupplementIntakeOut>()
    }
    val captureWrites = pendingWrites + doseLog.provisionalWrites(familyId)
    val awaitingIdentity = projectIntakes(emptyList(), captureWrites.filter { it.confirmedId == null },
        itemList.orEmpty(), familyId, day).isNotEmpty()
    val baseline = projection.baseline(landed, awaitingIdentity, intakesRead?.isFailure == true)
    val projectedWrites = projection.update(captureWrites, baseline.orEmpty().map { it.id }.toSet())
    val projected = projectIntakes(baseline.orEmpty(), projectedWrites, itemList.orEmpty(), familyId, day)
    OnCaptureConfirmed(pendingWrites, familyId, setOf("supplement_intake")) { retry++ }
    LaunchedEffect(pendingWrites) { doseLog.handoff(pendingWrites.map { it.idempotencyKey }.toSet()) }
    val taken: Map<String, Int>? = if (itemList == null || baseline == null) null else {
        itemList.associate { it.id to dosesOnScheduleDay(it, projected, day).count { dose -> dose.isTaken } }
    }
    val skipped = itemList.orEmpty().associate { it.id to dosesOnScheduleDay(it, projected, day).count { dose -> !dose.isTaken } }
    var picked by remember(subject) { mutableStateOf<SupplementOut?>(null) }
    var dose by remember { mutableStateOf("") }
    var date by remember { mutableStateOf(todayIso) }
    var time by remember { mutableStateOf(nowClock()) }
    var failure by remember { mutableStateOf<String?>(null) }
    var receipt by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(doseLog.undo.pending) { doseLog.onUndoSettled() }
    val sheetState = rememberModalBottomSheetState()


    fun log(s: SupplementOut) {
        // Both fields hold ASCII ISO values (nowClock, the pickers); one that still can't be read
        // is a failure line, never an uncaught crash in the click handler.
        val takenAt = runCatching { isoAtLocal(date, time) }.getOrElse {
            failure = "Couldn't log that dose — try again."
            return
        }
        quickDoseTimeProblem(takenAt)?.let {
            failure = it
            return
        }
        failure = null
        receipt = null
        // The regimen's own dose is implied; only an edited amount is recorded on the intake.
        val edited = dose.trim().takeIf { it.isNotEmpty() && it != doseLine(s).orEmpty() }
        val body = SupplementIntakeCreate(taken_on = quickDoseDay(s, takenAt, date), taken_at = takenAt, dose = edited)
        // The sheet uses the same immediate echo and five-second Undo transaction as the checklist.
        val armed = doseLog.defer(listOf(s to 1), takenAt, body = body)
        if (armed) {
            receipt = "${s.name} marked taken"
            picked = null
        } else failure = "${s.name} was just logged. Check today's doses before logging it again."

    }

    FocusPresentation { focusModifier ->
        ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState, modifier = focusModifier) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .testTag(QUICK_DOSE_SHEET_TAG)
                    .verticalScroll(rememberScrollState())
                    .navigationBarsPadding()
                    .padding(start = 20.dp, end = 20.dp, bottom = 24.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text(
                    "Log a dose",
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.routeFocusFallback().semantics { heading() },
                )
                MutedText("Record a dose of something you already track.")
                if (members.size > 1) {
                    MutedText("Person")
                    ChipRow(personOptions(members), subject) { id ->
                        if (id != subject) {
                            chosen = id
                            failure = null
                            receipt = null
                        }
                    }
                }
                DeceasedNotice(members.firstOrNull { it.id == subject })

                val state = items
                val rows = itemList?.let { quickDoseRows(it, todayIso, taken, skipped) }
                PrivateOmittedLine(listOf("supplements"), subject)
                when {
                    state == null -> SectionLoading()
                    // A failed read is not "nothing tracked" (read honesty): say so, offer the retry.
                    state.isFailure -> SectionReadError(
                        "${memberName?.let { "$it's" } ?: "The"} medications and supplements couldn't be loaded, so none are listed here.",
                        onRetry = { retry++ },
                    )
                    // Private ones may be tracked, so an empty list doesn't say that nothing is.
                    rows.isNullOrEmpty() -> if (!PrivateOmitted.has(listOf("supplements"), subject)) EmptyState(
                        Icons.Outlined.Medication,
                        if (memberName != null) "Nothing tracked for $memberName yet" else "Nothing tracked yet",
                    )
                    else -> Column(
                        Modifier
                            .heightIn(max = 320.dp)
                            .verticalScroll(rememberScrollState())
                            .selectableGroup()
                            .semantics { contentDescription = "Medications and supplements" },
                    ) {
                        rows.groupBy { it.supplement.kind == "medication" }.forEach { (isMed, group) ->
                            SectionLabel(if (isMed) "Medications" else "Supplements")
                            group.forEach { row ->
                                // A dose of this item is in an undo window, on the wire, or logged and
                                // not yet re-read: the shared guard says so rather than offer it again.
                                val blocked = doseLog.blockedFor(row.supplement.id)
                                QuickDoseRowItem(
                                    if (blocked && (taken?.get(row.supplement.id) ?: 0) == 0) row.copy(status = QUICK_DOSE_JUST_LOGGED) else row,
                                    selected = picked?.id == row.supplement.id,
                                    enabled = !blocked,
                                ) {
                                    picked = row.supplement
                                    dose = doseLine(row.supplement).orEmpty()
                                    failure = null
                                    receipt = null
                                }
                            }
                        }
                    }
                }

                picked?.let { s ->
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    OutlinedTextField(
                        value = dose,
                        onValueChange = { dose = it },
                                            label = { Text("Dose") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Column(Modifier.weight(1f)) {
                            DateField("Date", date, maxDate = todayIso, ) {
                                date = it
                                failure = null
                            }
                        }
                        Column(Modifier.weight(1f)) {
                            TimeField("Time", time, ) {
                                time = it
                                failure = null
                            }
                        }
                    }
                }
                // A refused time, a guarded or failed save, or the offline receipt — TalkBack hears it
                // (web shows these as toasts).
                failure?.let {
                    WriteError(it)
                } ?: receipt?.takeIf { doseLog.undo.pending != null }?.let {
                    Text(
                        it,
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }

                if (repo != null) RefusedIntakeReceipts(repo, pendingWrites, itemList.orEmpty(), familyId, subject)
                doseLog.RetainedDoses(subject)

                com.dossiermd.ui.design.UndoHost(doseLog.undo, doseLog.commitScope)
                Button(
                    onClick = { picked?.let(::log) },
                    enabled = picked != null && date.isNotBlank() && time.isNotBlank(),
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Log dose") }
                // Only into pages this user can open (a hidden page's link would lead nowhere).
                FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (medicationsOn) {
                        TextButton(onClick = { focusHandoff?.handoff(); onAddNew("medication", subject) }) { Text("Add a new medication") }
                    }
                    if (supplementsOn) {
                        TextButton(onClick = { focusHandoff?.handoff(); onAddNew("supplement", subject) }) { Text("Add a new supplement") }
                    }
                }
            }
        }
    }
}

/** One pickable item: a radio, the name, its dose and schedule, and today's status. */
@Composable
private fun QuickDoseRowItem(row: QuickDoseRow, selected: Boolean, enabled: Boolean, onSelect: () -> Unit) {
    val s = row.supplement
    Row(
        Modifier
            .fillMaxWidth()
            .selectable(selected = selected, enabled = enabled, onClick = onSelect, role = Role.RadioButton)
            .padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        RadioButton(selected = selected, onClick = null, enabled = enabled)
        Column(Modifier.weight(1f)) {
            Text(s.name, style = MaterialTheme.typography.bodyLarge)
            if (s.exclude_from_processing) MutedText("Kept private")
            MutedText(listOfNotNull(doseLine(s), scheduleSummary(s)).joinToString(" · "))
        }
        Text(
            row.status,
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}
