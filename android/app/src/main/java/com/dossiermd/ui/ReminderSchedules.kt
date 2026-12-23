package com.dossiermd.ui

import androidx.compose.runtime.*
import com.dossiermd.data.*
import com.dossiermd.notify.notificationDeliveryText
import com.dossiermd.ui.design.*
import com.dossiermd.ui.theme.Tone

// Doses are listed from their own regimens; cycle and journal nudges are set up on their own screens.
private val ELSEWHERE_EVENT_TYPES = setOf("supplement", "cycle", "journal")

/** Source schedules are distinct from resolved occurrences; only real source state becomes On/Off. */
internal fun isReminderScheduleSourceEvent(event: EventOut, todayIso: String): Boolean =
    event.status == "scheduled" && showsInReminders(event, todayIso) && event.event_type !in ELSEWHERE_EVENT_TYPES

/**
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
    onOpenSupplements: (String) -> Unit = onOpenRegimen) {
    val fid = session.activeFamilyId
    val names = members.associate { it.id to it.display_name }
    val blocked = rememberBlockedReminders()
    fun tag(state: String, active: Boolean, blocked: Boolean) = when {
        !active -> RowTrail.Tag(state, Tone.MUTED)
        blocked -> RowTrail.Tag(REMINDER_BLOCKED, Tone.MUTED)
        else -> RowTrail.Tag(state, Tone.TEAL)
    }
    val generation by repo.tokens.sessionBoundary.collectAsState()
    // The source-name rows refresh alongside the event-display adapter (web/iOS RegimenDisplayOwner).
    val doseOwner = listOf(repo, session.me.id, fid, session.selfMemberId, generation, authorizationGeneration, unlocked, SupplementsRefresh.version)
    val doses by key(doseOwner) {
        load(doseOwner) {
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
        load(fid to authorizationGeneration) {
            calendarOwnedRequest(onAuthorizationError) {
                if (session.flag("treatments")) repo.api.treatmentCycles(fid) else emptyList()
            }
        }
    }
    val notifications by key(fid, authorizationGeneration) {
        load(fid to authorizationGeneration) {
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
    val sections = mutableListOf<RecordSection>()
    // Read-safe: the screen lists which reads failed.
    val doseRows = doses?.getOrNull().orEmpty()
        .filter { aggregateRegimenVisible(it, session.selfMemberId, unlocked, false) }
        .filter { when (it.kind) { "medication" -> session.flag("medications"); "supplement" -> session.flag("supplements"); else -> session.flag("medications") && session.flag("supplements") } }.map { dose ->
        val times = dose.reminder_times.orEmpty()
        val state = when { !dose.active || dose.course_complete -> "Inactive"; times.isNotEmpty() -> "On"; dose.reminder_event_id != null -> "Scheduled"; else -> "Off" }
        val subtitle = listOfNotNull(
            listOfNotNull(names[dose.member_id], times.takeIf { it.isNotEmpty() }?.joinToString(", ") { fmtTime(it) }).joinToString(" · ").takeIf { it.isNotBlank() },
            if (dose.exclude_from_processing) "Kept private" else null,
            dose.dose?.let { "${trim(it)} ${dose.dose_unit.orEmpty()}" },
            preview(supplementId = dose.id),
        ).joinToString("\n")
        RecordRow(dose.name, subtitle,
            tag(state, state == "On" || state == "Scheduled", blocked.doses),
            { if (dose.kind == "supplement") onOpenSupplements(dose.member_id) else onOpenRegimen(dose.member_id) })
    }
    if (doseRows.isNotEmpty()) sections.add(RecordSection("Doses", doseRows))
    fun eventRows(kind: (EventOut) -> Boolean) = events.filter {
        isReminderScheduleSourceEvent(it, todayIso) && kind(it)
    }.map { event ->
        val time = eventTimeLabel(event)
        val subtitle = listOfNotNull(
            listOfNotNull(names[event.member_id], recurrenceSummary(event), time, fmtDate(event.scheduled_for))
                .joinToString(" · ").takeIf { it.isNotBlank() },
            preview(eventId = event.id),
        ).joinToString("\n")
        RecordRow(event.title, subtitle,
            tag("On", true, blocked.others), { onOpenEvent(event) },
            selected = if (selectionEnabled) event.id == selectedEventId else null)
    }
    val measurements = eventRows { it.event_type == "measurement" }
    if (measurements.isNotEmpty()) sections.add(RecordSection("Measurements", measurements))
    // Read-safe: the screen lists which reads failed.
    val care = eventRows { !isReminderEvent(it) } + treatments?.getOrNull().orEmpty().map { treatment ->
        val subtitle = listOfNotNull(
            listOfNotNull(names[treatment.member_id], "${treatment.cycle_length_days}-day cycles").joinToString(" · ").takeIf { it.isNotBlank() },
            preview(eventId = treatment.reminders_event_id),
        ).joinToString("\n")
        RecordRow(treatment.regimen, subtitle,
            tag(if (treatment.reminders_event_id != null) "On" else "Off", treatment.reminders_event_id != null, blocked.others), { onOpenTreatments(treatment.member_id) })
    }
    if (care.isNotEmpty()) sections.add(RecordSection("Appointments & treatments", care))
    val others = eventRows { isReminderEvent(it) && it.event_type != "measurement" }
    if (others.isNotEmpty()) sections.add(RecordSection("Sleep & other reminders", others))
    RegimenDisplayFeedback(doseRows.isNotEmpty() || events.any { isReminderScheduleSourceEvent(it, todayIso) && it.supplement_id != null })
    RecordListBody(sections)
    if (doses?.isFailure == true) MutedText("Dose schedules couldn't be loaded.")
    if (treatments?.isFailure == true) MutedText("Treatment reminders couldn't be loaded.")
    if (notifications?.isFailure == true) MutedText("Notification previews couldn't be loaded.")
    if (sections.isEmpty() && doses?.isSuccess == true && treatments?.isSuccess == true) MutedText("No reminder schedules set up yet.")
}
