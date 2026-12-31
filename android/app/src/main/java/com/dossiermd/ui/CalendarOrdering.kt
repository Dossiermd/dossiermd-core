package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.dossiermd.data.EventOut
import java.time.OffsetDateTime
import kotlinx.coroutines.delay

// Twin: web/src/lib/schedule.ts ↔ ios/DossierMD/UI/CalendarOrdering.swift, on the vectors in
// tests/fixtures/reminder_due_v1.json. Untimed events follow timed events;
// the id makes equal times deterministic. Month's same-day occurrences use just this order.
internal val eventTimeOrder = compareBy<EventOut>(
    { it.scheduled_time?.takeIf(String::isNotBlank) ?: "99:99" }, { it.id },
)

// Agenda spans different dates, unlike Month's Today panel: compare dates before the same clocks.
internal val eventChronologicalOrder = compareBy<EventOut> { it.scheduled_for }.then(eventTimeOrder)

/** A reminder by its type, or a custom one (type "other") the person made as a reminder.
 *  TWIN: web/src/lib/schedule.ts ↔ iOS UI/CalendarOrdering.swift. */
internal fun isReminderEvent(event: EventOut): Boolean =
    event.is_reminder || event.event_type in REMINDER_EVENT_TYPES

/** What the Reminders page lists: every reminder, and each appointment still to come. A custom
 *  appointment stays on the calendar. TWIN: as [isReminderEvent]. */
internal fun showsInReminders(event: EventOut, todayIso: String): Boolean =
    isReminderEvent(event) ||
        (event.status == "scheduled" && event.event_type != "other" && event.scheduled_for >= todayIso)

/** A reminder whose unanswered day is over once it passes ("hide past reminders"). A one-off custom
 *  reminder stays until someone answers it. TWIN: as [isReminderEvent]. */
internal fun reminderLapses(event: EventOut): Boolean =
    isReminderEvent(event) && (event.event_type != "other" || event.recurrence_interval != null)

/** A reminder that is turned off. An appointment stays planned when its reminder is off.
 *  TWIN: as [isReminderEvent]; the server leaves these out of `GET /events` by default. */
internal fun isReminderOff(event: EventOut): Boolean =
    !event.remind && event.status == "scheduled" && isReminderEvent(event)

// The server resolved the instant (`reminder_due_at`); without one, the start of its day (UTC).
private fun EventOut.dueMs(): Long =
    OffsetDateTime.parse(reminder_due_at ?: "${scheduled_for}T00:00:00Z").toInstant().toEpochMilli()

/** Reminders by the instant they are due, then id. */
internal val reminderDueOrder = compareBy<EventOut>({ it.dueMs() }, { it.id })

/** Due now: it is on, its instant has come and nobody has resolved it. */
internal fun isReminderDue(event: EventOut, nowMs: Long): Boolean =
    event.remind && event.status == "scheduled" && event.dueMs() <= nowMs

internal const val ANY_TIME_TODAY = "Any time today"
internal const val REMINDER_ZONE_MISSING = "Time zone not set — review reminder"

/** A timed reminder that never named its zone, so its time is a guess. A regimen's reminder takes
 *  its zone from the regimen's own schedule and is not reviewed here. */
internal fun reminderZoneMissing(event: EventOut): Boolean =
    isReminderEvent(event) && !event.scheduled_time.isNullOrBlank() &&
        event.timezone.isNullOrEmpty() && event.supplement_id == null

/** What a reminder's row adds about its time; null when the clock time says it all. */
internal fun reminderTimeNote(event: EventOut, todayIso: String): String? = when {
    event.status != "scheduled" || !isReminderEvent(event) -> null
    reminderZoneMissing(event) -> REMINDER_ZONE_MISSING
    event.scheduled_time.isNullOrBlank() && event.scheduled_for == todayIso -> ANY_TIME_TODAY
    else -> null
}

/** The current time, renewed at every minute and when the app is shown again: event times are
 *  whole minutes, so a list bucketed on it moves a reminder exactly when it falls due.
 *  Twin: web/src/lib/useMinuteClock.ts ↔ iOS EventAgenda's TimelineView. */
@Composable
internal fun rememberMinuteClock(clock: () -> Long = System::currentTimeMillis): Long {
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var now by remember { mutableLongStateOf(clock()) }
    LaunchedEffect(lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                now = clock()
                delay(MINUTE_MS - now % MINUTE_MS)
            }
        }
    }
    return now
}

private const val MINUTE_MS = 60_000L
