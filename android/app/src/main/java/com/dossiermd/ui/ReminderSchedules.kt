package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.*
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.notify.notificationDeliveryText
import com.dossiermd.ui.design.*
import com.dossiermd.ui.theme.Tone
import com.google.gson.JsonObject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody

/** Source schedules are distinct from resolved occurrences; only real source state becomes On/Off.
 *  Doses are listed from their own regimens. */
internal fun isReminderScheduleSourceEvent(event: EventOut, todayIso: String): Boolean =
    event.status == "scheduled" && showsInReminders(event, todayIso) && event.event_type != "supplement"

/** The PATCH that turns one event's reminder on or off. */
internal fun remindBody(on: Boolean) = JsonObject().apply { addProperty("remind", on) }.toString()
    .toRequestBody("application/json; charset=utf-8".toMediaType())

/** Beside a reminder that was turned off, on the page it belongs to: turns that one on again, so
 *  nobody has to set up a second. Nothing for one that is on.
 *  TWIN: web components/TurnOnReminder.tsx ↔ iOS Screens/ReminderSchedules.swift. */
@Composable
internal fun TurnOnReminder(event: EventOut, enabled: Boolean, onClick: () -> Unit) {
    if (!event.remind) TextButton(enabled = enabled, onClick = onClick) { Text("Turn on") }
}

/** Every reminder the unit has, each with a switch where it can be turned on or off here.
 * TWIN: web components/ReminderSchedules.tsx ↔ iOS Screens/ReminderSchedules.swift.
 *
 * [onOpenRegimen] opens the Medications screen for a member; [onOpenSupplements] opens the
 * Supplements screen for one. A dose row navigates by its own kind, so a supplement reminder
 * never lands on the medication list where the row the user tapped is not shown.
 */
@Composable
internal fun ReminderSchedules(repo: DossierMDRepository, session: Session, events: List<EventOut>, members: List<MemberDto>, todayIso: String,
    onOpenEvent: (EventOut) -> Unit, onOpenRegimen: (String) -> Unit, onOpenTreatments: (String) -> Unit,
    selectedEventId: String? = null, selectionEnabled: Boolean = false,
    authorizationGeneration: Int = 0,
    unlocked: Boolean = true,
    onAuthorizationError: (Throwable) -> Boolean = { false },
    onOpenSupplements: (String) -> Unit = onOpenRegimen,
    onChanged: () -> Unit = {}) {
    val fid = session.activeFamilyId
    val names = members.associate { it.id to it.display_name }
    val blocked = rememberBlockedReminders()
    val editable = canEdit(session)
    val offline = OfflineState.offline
    var retry by remember { mutableIntStateOf(0) }
    var treatmentRefresh by remember { mutableIntStateOf(0) }
    val generation by repo.tokens.formEpoch.collectAsState()
    // The source-name rows refresh alongside the event-display adapter (web/iOS RegimenDisplayOwner).
    val doseOwner = listOf(repo, session.me.id, fid, session.selfMemberId, generation, authorizationGeneration, SupplementsRefresh.version)
    // A new version re-reads behind the rows on screen; a new owner starts afresh.
    val doses by key(doseOwner.dropLast(1)) {
        load(doseOwner + retry) {
            calendarOwnedRequest(onAuthorizationError) {
                // The flag key is "medications" everywhere else; an unknown key reads as on.
                if (session.flag("medications") || session.flag("supplements")) {
                    repo.api.supplements(fid)
                } else {
                    emptyList()
                }
            }
        }
    }
    val treatments by key(fid, authorizationGeneration) {
        load(listOf(fid, authorizationGeneration, treatmentRefresh, retry)) {
            calendarOwnedRequest(onAuthorizationError) {
                if (session.flag("treatments")) repo.api.treatmentCycles(fid) else emptyList()
            }
        }
    }
    val notifications by key(fid, authorizationGeneration) {
        load(listOf(fid, authorizationGeneration, retry)) {
            calendarOwnedRequest(onAuthorizationError) { repo.api.notifications(fid) }
        }
    }
    // Each row previews its OWN push notification, not a single arbitrary pick — a household
    // with several pending reminders used to show one unrelated "Notification wording" card
    // regardless of which row you were looking at.
    fun preview(eventId: String? = null, supplementId: String? = null): String? {
        val match = notifications?.getOrNull()?.firstOrNull { n ->
            n.kind == "reminder" && !n.read &&
                ((eventId != null && n.event_id == eventId) || (supplementId != null && n.supplement_id == supplementId))
        } ?: return null
        val (title, body) = notificationDeliveryText(match)
        return "Notification: " + if (body.isNotBlank()) "$title — $body" else title
    }
    // What a switch was last set to, until its own list has been read again.
    val chosen = remember(fid, authorizationGeneration) { mutableStateMapOf<String, Boolean>() }
    var busy by remember(fid, authorizationGeneration) { mutableStateOf(emptySet<String>()) }
    var switchError by remember(fid, authorizationGeneration) { mutableStateOf<String?>(null) }
    fun settle(kind: String) = chosen.keys.filter { it.startsWith(kind) && it !in busy }.forEach(chosen::remove)
    LaunchedEffect(doses) { settle("dose/") }
    LaunchedEffect(treatments) { settle("treatment/") }
    LaunchedEffect(events) { settle("event/") }
    val scope = rememberCoroutineScope()
    fun switchTo(id: String, title: String, on: Boolean, write: suspend () -> Unit, saved: () -> Unit) {
        if (id in busy) return
        busy = busy + id
        chosen[id] = on
        switchError = null
        scope.launch {
            try {
                val done = withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { calendarOwnedRequest(onAuthorizationError) { write() }; true }
                if (done == null) {
                    switchError = UNCONFIRMED_WRITE_MESSAGE
                    chosen.remove(id)
                }
                saved()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                chosen.remove(id)
                switchError = "$title: " + friendlyWriteError(error, "Couldn't change this reminder. Try again.")
            } finally {
                busy = busy - id
            }
        }
    }
    /** A switch where the reminder can be changed here, else its [state] as a tag. */
    fun trail(id: String, title: String, state: String, on: Boolean, canSwitch: Boolean, set: (Boolean) -> Unit) =
        if (editable && canSwitch) {
            RowTrail.Toggle(chosen[id] ?: on, enabled = !offline && id !in busy, label = "Remind about $title", onChange = set)
        } else {
            RowTrail.Tag(state, if (on) Tone.TEAL else Tone.MUTED)
        }
    val sections = mutableListOf<RecordSection>()
    // Read-safe: the screen lists which reads failed.
    val doseRows = doses?.getOrNull().orEmpty()
        .filter { aggregateRegimenVisible(it, session.selfMemberId, unlocked, false) }
        .filter { when (it.kind) { "medication" -> session.flag("medications"); "supplement" -> session.flag("supplements"); else -> session.flag("medications") && session.flag("supplements") } }.map { dose ->
        val times = dose.reminder_times.orEmpty()
        val state = when { !dose.active || dose.course_complete -> "Inactive"; dose.frequency == "as_needed" || dose.schedule?.pattern == "as_needed" -> "As needed"; times.isNotEmpty() -> "On"; dose.reminder_event_id != null -> "Scheduled"; else -> "Off" }
        val on = state == "On" || state == "Scheduled"
        val id = "dose/${dose.id}"
        val subtitle = listOfNotNull(
            listOfNotNull(REMINDER_BLOCKED.takeIf { on && blocked.doses }, names[dose.member_id], times.takeIf { it.isNotEmpty() }?.joinToString(", ") { fmtTime(it) }).joinToString(" · ").takeIf { it.isNotBlank() },
            if (dose.exclude_from_processing) "Kept private" else null,
            dose.dose?.let { "${trim(it)} ${dose.dose_unit.orEmpty()}" },
            preview(supplementId = dose.id),
        ).joinToString("\n")
        RecordRow(dose.name, subtitle,
            trail(id, dose.name, state, on, canSwitch = on || state == "Off") { next ->
                val schedule = scheduleOf(dose, todayIso).let { normalizeForSave(setRemind(it, next), it.tz ?: displayZone().id) }
                val problem = if (next) scheduleProblem(schedule) else null
                if (problem != null) switchError = "${dose.name}: $problem"
                else switchTo(id, dose.name, next, { repo.api.updateSupplement(fid, dose.id, SupplementUpdate(schedule = schedule).toBody()) }) {
                    SupplementsRefresh.bump()
                    onChanged()
                }
            },
            { if (dose.kind == "supplement") onOpenSupplements(dose.member_id) else onOpenRegimen(dose.member_id) })
    }
    if (doseRows.isNotEmpty()) sections.add(RecordSection("Doses", doseRows))
    fun eventRows(kind: (EventOut) -> Boolean) = events.filter {
        isReminderScheduleSourceEvent(it, todayIso) && kind(it)
    }.map { event ->
        val time = eventTimeLabel(event)
        val id = "event/${event.id}"
        val subtitle = listOfNotNull(
            listOfNotNull(REMINDER_BLOCKED.takeIf { event.remind && blocked.others }, names[event.member_id], recurrenceSummary(event), time, fmtDate(event.scheduled_for))
                .joinToString(" · ").takeIf { it.isNotBlank() },
            preview(eventId = event.id),
        ).joinToString("\n")
        RecordRow(event.title, subtitle,
            // A treatment's days follow the treatment's own row.
            trail(id, event.title, if (event.remind) "On" else "Off", event.remind, canSwitch = event.supplement_id == null && event.treatment_cycle_id == null) { next ->
                switchTo(id, event.title, next, { repo.api.updateEvent(fid, event.id, remindBody(next)) }, onChanged)
            }, { onOpenEvent(event) },
            selected = if (selectionEnabled) event.id == selectedEventId else null)
    }
    val measurements = eventRows { it.event_type == "measurement" }
    if (measurements.isNotEmpty()) sections.add(RecordSection("Measurements", measurements))
    // Read-safe: the screen lists which reads failed.
    val care = eventRows { !isReminderEvent(it) } + treatments?.getOrNull().orEmpty().map { treatment ->
        val on = treatment.reminders_event_id != null
        val finished = treatment.status in TREATMENT_FINISHED_STATUSES
        // The server turns reminders on only for an active course with a treatment day still ahead.
        val canTurnOn = treatment.status == "active" &&
            nextInfusion(treatment.started_on, treatment.cycle_length_days, treatment.cycles_planned, todayIso) != null
        val state = when {
            finished -> "Finished"
            on -> "On"
            canTurnOn -> "Off"
            treatment.status == "active" -> "No upcoming day"
            else -> TREATMENT_STATUS_LABEL[treatment.status] ?: "Off"
        }
        val id = "treatment/${treatment.id}"
        val subtitle = listOfNotNull(
            listOfNotNull(REMINDER_BLOCKED.takeIf { on && blocked.others }, names[treatment.member_id], "${treatment.cycle_length_days}-day cycles").joinToString(" · ").takeIf { it.isNotBlank() },
            preview(eventId = treatment.reminders_event_id),
        ).joinToString("\n")
        RecordRow(treatment.regimen, subtitle,
            trail(id, treatment.regimen, state, on, canSwitch = !finished && (on || canTurnOn)) { next ->
                switchTo(id, treatment.regimen, next, {
                    if (next) repo.api.armTreatmentReminders(fid, treatment.id) else repo.api.disarmTreatmentReminders(fid, treatment.id)
                }) { treatmentRefresh++; onChanged() }
            }, { onOpenTreatments(treatment.member_id) })
    }
    if (care.isNotEmpty()) sections.add(RecordSection("Appointments & treatments", care))
    val others = eventRows { isReminderEvent(it) && it.event_type != "measurement" }
    if (others.isNotEmpty()) sections.add(RecordSection("Sleep & other reminders", others))
    RegimenDisplayFeedback(doseRows.isNotEmpty() || events.any { isReminderScheduleSourceEvent(it, todayIso) && it.supplement_id != null })
    switchError?.let { WriteError(it) }
    RecordListBody(sections)
    if (editable && offline && sections.isNotEmpty()) MutedText("Connect to turn reminders on or off.")
    if (doses?.isFailure == true) MutedText("Dose schedules couldn't be loaded.")
    if (treatments?.isFailure == true) MutedText("Treatment reminders couldn't be loaded.")
    if (notifications?.isFailure == true) MutedText("Notification previews couldn't be loaded.")
    if (listOf(doses, treatments, notifications).any { it?.isFailure == true }) TextButton(onClick = { retry++ }) { Text("Try again") }
    // Only when every list was read: a failed one may hold reminders.
    if (sections.isEmpty() && doses?.isSuccess == true && treatments?.isSuccess == true) MutedText("No reminders set up.")
}
