package com.dossiermd.ui

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.EventOut
import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventResolve
import com.dossiermd.data.MemberDto
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.*
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import com.google.gson.GsonBuilder
import com.google.gson.JsonNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody

/** "Tokyo time" when the event's clock time is in a zone other than the account's; the time itself
 *  is never converted. TWIN: web/src/lib/eventActions.ts ↔ iOS Screens/CalendarScreen.swift. */
internal fun eventZoneNote(event: EventOut, context: FormatContext = DateFormatPrefs.context): String? =
    if (event.scheduled_time.isNullOrEmpty()) null else proposalZoneNote(event.timezone, context.timezone)

/** An event's clock time with its zone note, null when it has none.
 *  TWIN: web/src/lib/eventActions.ts ↔ iOS Screens/CalendarScreen.swift. */
internal fun eventTimeLabel(event: EventOut, context: FormatContext = DateFormatPrefs.context): String? {
    val time = event.scheduled_time?.takeIf { it.isNotEmpty() } ?: return null
    return listOfNotNull(fmtTime(time, context), eventZoneNote(event, context)).joinToString(" · ")
}

/** The zone to send with an event: the one it has, else the account's for a time just entered. A
 *  stored time without a zone stays without one, unless the person adopts the account's: the
 *  editor's own zone would be a guess.
 *  TWIN: web/src/lib/eventActions.ts ↔ iOS Screens/CalendarScreen.swift. */
internal fun eventTimezone(time: String?, existing: EventOut? = null, adopt: Boolean = false): String? =
    existing?.timezone
        ?: if (time.isNullOrBlank() || (!adopt && time == existing?.scheduled_time)) null else displayZone().id

/** The fields the event form owns, so leaving one empty in an edit clears it. */
internal val EVENT_FORM_CLEARS = setOf(
    "scheduled_time", "notes", "location", "metric_type", "custom_metric", "screening_key",
    "recurrence_interval", "recurrence_unit", "recurrence_weekdays", "recurrence_until", "recurrence_count",
)

/** An edit's PATCH body: a field in [clear] left empty is sent as null, or the server would keep
 *  the old value (Gson drops nulls). TWIN: iOS Data/ApiModelsCare.swift `EventUpdateBody`. */
internal fun EventCreate.toUpdateBody(clear: Set<String> = emptySet()): RequestBody {
    val body = AppGson.toJsonTree(this).asJsonObject
    for (key in clear) if (!body.has(key)) body.add(key, JsonNull.INSTANCE)
    return GsonBuilder().serializeNulls().create().toJson(body)
        .toRequestBody("application/json; charset=utf-8".toMediaType())
}

// TWIN: web/src/lib/eventActions.ts ↔ iOS Screens/CalendarScreen.swift.
internal fun rescheduledEventCreate(event: EventOut, date: String): EventCreate {
    // Leave recurrence on the original: copying it would start a second series.
    return EventCreate(
        member_id = event.member_id,
        event_type = event.event_type,
        is_reminder = event.is_reminder.takeIf { it },
        remind = event.remind.takeIf { !it },
        title = event.title,
        notes = event.notes,
        location = event.location,
        scheduled_for = date,
        scheduled_time = event.scheduled_time,
        timezone = event.timezone,
        reminder_days_before = event.reminder_days_before,
        record_id = event.record_id,
        metric_type = event.metric_type,
        custom_metric = event.custom_metric,
        questionnaire_key = event.questionnaire_key,
        screening_key = event.screening_key,
    )
}

// TWIN: web/src/lib/eventActions.ts ↔ iOS Screens/CalendarScreen.swift.
internal fun canRescheduleEvent(event: EventOut): Boolean =
    event.event_type != "supplement" && event.supplement_id == null &&
        event.document_id == null && event.treatment_cycle_id == null &&
        !event.exclude_from_processing

private data class CalendarUiOwner(
    val repository: DossierMDRepository,
    val accountId: String,
    val familyId: String,
    val selfMemberId: String?,
    val activePersonId: String?,
    val role: String,
    val editable: Boolean,
    val day: java.time.LocalDate,
)

private class CalendarOwnerLease {
    @Volatile var active = true
}

private data class EventSelection(
    val selectedId: String?,
    val enabled: Boolean,
    val onOpen: (EventOut) -> Unit,
    /** Something listed above the agenda changed an event: read them again. */
    val onChanged: () -> Unit,
)

/** The read of a month older than the default event read: the last window that loaded stays while
 *  the next one loads. */
private data class MonthRead(
    val events: List<EventOut>?,
    val loading: Boolean,
    val failed: Boolean,
    val onRetry: () -> Unit,
)

private const val MONTH_LOADING = "Loading this month…"
private const val MONTH_FAILED = "Couldn't load this month. Try again."

private fun calendarOwner(
    repo: DossierMDRepository,
    session: Session,
    day: java.time.LocalDate,
) = CalendarUiOwner(
    repository = repo,
    accountId = session.me.id,
    familyId = session.activeFamilyId,
    selfMemberId = session.selfMemberId,
    activePersonId = ActivePerson.memberId,
    role = session.role,
    editable = canEdit(session),
    day = day,
)

internal suspend fun <T> calendarOwnedRequest(
    onAuthorizationError: (Throwable) -> Boolean,
    request: suspend () -> T,
): T = try {
    request().also { currentCoroutineContext().ensureActive() }
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    // A transport may finish in NonCancellable; a disposed account must publish nothing.
    currentCoroutineContext().ensureActive()
    onAuthorizationError(error)
    throw error
}

private fun <T> calendarResult(state: ScopedReadState<T>): Result<T>? = when {
    state.data != null -> Result.success(state.data)
    state.error != null -> Result.failure(state.error)
    else -> null
}

@Composable
fun CalendarScreen(
    repo: DossierMDRepository,
    session: Session,
    onOpenReminders: () -> Unit,
    onChanged: () -> Unit = {},
    // Route arguments of `calendar/{memberId}?event={eventId}` — a notification or a person's
    // calendar link lands scoped to that person, on that event.
    preselectMemberId: String? = null,
    initialEventId: String? = null,
    onInitialEventResolved: (EventOut) -> Unit = {},
    today: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
    unlocked: Boolean = true,
) {
    val owner = calendarOwner(repo, session, today)
    key(owner) {
        val gridToday = today
        // "" = everyone; otherwise show only one person's events (agenda + Today + month grid).
        var memberFilter by remember(preselectMemberId) { mutableStateOf(preselectMemberId.orEmpty()) }
        var monthView by remember { mutableStateOf(false) }
        val gridMonth = remember(monthView) { mutableStateOf(java.time.YearMonth.from(gridToday)) }
        var optionsOpen by remember { mutableStateOf(false) }
        var selectionContext by remember { mutableStateOf(0) }
        val invalidateSelection: () -> Unit = { selectionContext++ }
        EventAgenda(
            repo = repo,
            session = session,
            onChanged = onChanged,
            unlocked = unlocked,
            title = "Calendar",
            titleVariant = ScreenTitleVariant.PROMINENT,
            todayDate = today,
            addLabel = "Add an event",
            calendarLayout = true,
            monthView = monthView,
            gridWindow = if (monthView) calendarGridWindow(gridMonth.value, gridToday) else null,
            selectionContext = selectionContext,
            onToggleMonth = {
                invalidateSelection()
                monthView = !monthView
            },
            addDefaultType = "appointment",
            addDefaultMemberId = effectiveEventMemberId(memberFilter, session.defaultPersonId),
            initialEventId = initialEventId,
            onInitialEventResolved = { event ->
                memberFilter = event.member_id
                onInitialEventResolved(event)
            },
            filter = { memberFilter.isBlank() || it.member_id == memberFilter },
            headerAction = { roster ->
                TextButton(
                    onClick = { optionsOpen = !optionsOpen },
                    contentPadding = PaddingValues(0.dp),
                ) { Text("Calendar options") }
                if (optionsOpen) {
                    if (roster.size > 1) ChipRow(
                        options = listOf("" to "Everyone") + personOptions(roster),
                        selected = memberFilter,
                        onSelect = {
                            invalidateSelection()
                            memberFilter = it
                        },
                    )
                    OutlinedButton(onClick = onOpenReminders, modifier = Modifier.fillMaxWidth()) {
                        Text("Measurement reminders")
                    }
                }
            },
            // Today's agenda first, then the month grid — both share the agenda's stable-ID
            // selection and the same event-detail body.
            topContent = { allEvents, members, hidePast, selection, _, _, monthRead ->
                if (monthView) {
                    val nameById = members.associate { it.id to it.display_name }
                    val shows: (EventOut) -> Boolean = { memberFilter.isBlank() || it.member_id == memberFilter }
                    val todays = allEvents
                        .filter(shows)
                        .filter { occurrencesInRange(it, gridToday, gridToday).isNotEmpty() }
                        .sortedWith(eventTimeOrder)
                    SectionCard("Today") {
                        if (todays.isEmpty()) {
                            MutedText("Nothing scheduled today.")
                        } else {
                            todays.forEach { e ->
                                RowItem(
                                    title = LocalRegimenEventDisplay.current(e).title,
                                    subtitle = listOfNotNull(if (LocalRegimenEventDisplay.current(e).keptPrivate) "Kept private" else null, eventTimeLabel(e), nameById[e.member_id])
                                        .joinToString(" · ").ifBlank { "All day" },
                                    onClick = { selection.onOpen(e) },
                                    selected = selection.enabled.takeIf { it }?.let {
                                        e.id == selection.selectedId
                                    },
                                )
                            }
                        }
                    }
                    SectionCard {
                        if (monthRead?.loading == true) {
                            MutedText(MONTH_LOADING)
                        } else if (monthRead?.failed == true) {
                            WriteError(MONTH_FAILED)
                            TextButton(onClick = monthRead.onRetry) { Text("Retry month") }
                        }
                        MonthGrid(
                            events = (monthRead?.events ?: allEvents).filter(shows),
                            members = members,
                            hidePast = hidePast,
                            today = gridToday,
                            onEventClick = selection.onOpen,
                            selectedEventId = selection.selectedId,
                            selectionEnabled = selection.enabled,
                            onDayOpen = invalidateSelection,
                            onWindowChange = invalidateSelection,
                            onFilterChange = invalidateSelection,
                            month = gridMonth,
                            readMessage = when {
                                monthRead?.loading == true -> MONTH_LOADING
                                monthRead?.failed == true -> MONTH_FAILED
                                else -> null
                            },
                        )
                    }
                }
            },
        )
    }
}

/** Event types that are recurring "log something" nudges — the Reminders page
 *  collects exactly these (measurement readings, supplement doses, sleep logs),
 *  as opposed to one-off appointments/tests on the Calendar. Kept in one place so
 *  the filter (and the history timeline, which excludes these) never silently drops
 *  or mislabels a reminder kind (it used to show only measurements, hiding supplement
 *  reminders — and reminders leaked into the history timeline as "appointments").
 *  Mirrors the web `REMINDER_EVENT_TYPES` / backend `SELF_LOG_REMINDER_TYPES`. */
val REMINDER_EVENT_TYPES =
    setOf("measurement", "supplement", "sleep", "cycle", "assessment", "checkin", "journal")

/** The dedicated Reminders page — the same agenda filtered to reminders and the
 *  appointments still to come; Add asks what the reminder is for. Mirrors the web Reminders page. */
@Composable
fun RemindersScreen(repo: DossierMDRepository, session: Session, onChanged: () -> Unit = {},
    onOpenRegimen: ((String) -> Unit)? = null, onOpenTreatments: (String) -> Unit = {},
    todayDate: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
    // A supplement dose row opens the Supplements screen; defaults to the medication route so
    // existing callers keep one destination until they wire both.
    onOpenSupplements: ((String) -> Unit)? = onOpenRegimen,
    unlocked: Boolean = true,
    clock: () -> Long = System::currentTimeMillis) {
    EventAgenda(
        repo = repo,
        session = session,
        onChanged = onChanged,
        unlocked = unlocked,
        title = "Reminders", reminderLayout = true, todayDate = todayDate, clock = clock,
        intro = "Doses, readings and planned care",
        topContent = { events, members, _, selection, authorizationGeneration, onAuthorizationError, _ ->
            NotificationsOffBanner()
            ReminderSchedules(
                repo,
                session,
                events,
                members,
                todayDate.toString(),
                selection.onOpen,
                { onOpenRegimen?.invoke(it) },
                onOpenTreatments,
                selectedEventId = selection.selectedId,
                selectionEnabled = selection.enabled,
                authorizationGeneration = authorizationGeneration,
                unlocked = unlocked,
                onAuthorizationError = onAuthorizationError,
                onOpenSupplements = { onOpenSupplements?.invoke(it) },
                onChanged = selection.onChanged,
            )
        },
        addLabel = "Add reminder",
        addDefaultType = "measurement",
        addDefaultMemberId = session.defaultPersonId,
        emptyText = "No upcoming or past reminders.",
        overdueLabel = "Due now",
        filter = { showsInReminders(it, todayDate.toString()) && (it.remind || it.status != "scheduled") },
    )
}

/** Shared events agenda: lists overdue/upcoming/past events (optionally filtered),
 *  with add/edit/resolve/delete via the canonical event dialogs. Powers both the
 *  Calendar and Reminders pages so their rows and logic never diverge. */
@Composable
private fun EventAgenda(
    repo: DossierMDRepository,
    session: Session,
    title: String,
    addLabel: String,
    addDefaultType: String,
    addDefaultMemberId: String?,
    filter: (EventOut) -> Boolean,
    initialEventId: String? = null,
    onInitialEventResolved: (EventOut) -> Unit = {},
    titleVariant: ScreenTitleVariant = ScreenTitleVariant.STANDARD,
    intro: String? = null,
    emptyText: String = "Nothing scheduled.",
    overdueLabel: String = "Overdue",
    headerAction: (@Composable (List<MemberDto>) -> Unit)? = null,
    calendarLayout: Boolean = false,
    reminderLayout: Boolean = false,
    monthView: Boolean = false,
    // Set while the month grid shows a month the default event read does not reach.
    gridWindow: CalendarGridWindow? = null,
    onToggleMonth: (() -> Unit)? = null,
    todayDate: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
    clock: () -> Long = System::currentTimeMillis,
    selectionContext: Any? = Unit,
    // Optional content above the agenda, given the loaded events/members/hide-past flag
    // and the agenda's stable-ID selection — so month/reminder rows reuse its mutation wiring.
    topContent: (@Composable (
        List<EventOut>,
        List<MemberDto>,
        Boolean,
        EventSelection,
        Int,
        (Throwable) -> Boolean,
        MonthRead?,
    ) -> Unit)? = null,
    // Called after any event mutation so the caller can refresh app-global views — the
    // notifications bell (event changes add / cascade-delete / advance reminders) doesn't
    // live on this screen, so a local refresh alone leaves it stale until foreground/SSE.
    onChanged: () -> Unit = {},
    unlocked: Boolean = true,
) {
    val owner = calendarOwner(repo, session, todayDate)
    key(owner) {
        CalendarAuthorizationBoundary(
            title = title,
            titleVariant = titleVariant,
            intro = intro,
            // Calendar joins Trends' sub-tabs; Reminders/Notifications moved to More · System
            // (see `trendsDests`/`moreGroups` in ShellTables.kt) — the two EventAgenda callers.
            eyebrow = if (calendarLayout) "Track · Calendar" else "More · System",
        ) { authorizationGeneration, onAuthorizationError ->
            RegimenDisplayContent(repo, session, unlocked, false, onAuthorizationError) {
            EventAgendaContent(
                repo = repo,
                session = session,
                owner = owner,
                authorizationGeneration = authorizationGeneration,
                onAuthorizationError = onAuthorizationError,
                title = title,
                addLabel = addLabel,
                addDefaultType = addDefaultType,
                addDefaultMemberId = addDefaultMemberId,
                filter = filter,
                initialEventId = initialEventId,
                onInitialEventResolved = onInitialEventResolved,
                titleVariant = titleVariant,
                intro = intro,
                emptyText = emptyText,
                overdueLabel = overdueLabel,
                headerAction = headerAction,
                calendarLayout = calendarLayout,
                reminderLayout = reminderLayout,
                monthView = monthView,
                gridWindow = gridWindow,
                onToggleMonth = onToggleMonth,
                todayDate = todayDate,
                clock = clock,
                selectionContext = selectionContext,
                topContent = topContent,
                onChanged = onChanged,
            )
            }
        }
    }
}

@Composable
private fun CalendarAuthorizationBoundary(
    title: String,
    titleVariant: ScreenTitleVariant,
    intro: String?,
    eyebrow: String,
    content: @Composable (Int, (Throwable) -> Boolean) -> Unit,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(title, eyebrow = eyebrow, titleVariant = titleVariant, intro = intro) {
            ListReadError(
                title = "Could not load calendar",
                description = "Access to this calendar was rejected. Retry before showing protected health data again.",
                error = rejection.first,
                attemptedAt = rejection.second,
                onRetry = {
                    authorizationFailure = null
                    authorizationGeneration++
                },
            )
        }
        return
    }

    key(authorizationGeneration) {
        val claimedGeneration = authorizationGeneration
        val lease = remember { CalendarOwnerLease() }
        DisposableEffect(lease) {
            onDispose { lease.active = false }
        }
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            val rejected = OfflinePolicy.isSessionRejected(error)
            if (rejected && lease.active && claimedGeneration == authorizationGeneration) {
                lease.active = false
                authorizationFailure = error to System.currentTimeMillis()
            }
            rejected
        }
        content(claimedGeneration, rejectIfUnauthorized)
    }
}

@Composable
private fun EventAgendaContent(
    repo: DossierMDRepository,
    session: Session,
    owner: CalendarUiOwner,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    title: String,
    addLabel: String,
    addDefaultType: String,
    addDefaultMemberId: String?,
    filter: (EventOut) -> Boolean,
    initialEventId: String?,
    onInitialEventResolved: (EventOut) -> Unit,
    titleVariant: ScreenTitleVariant,
    intro: String?,
    emptyText: String,
    overdueLabel: String,
    headerAction: (@Composable (List<MemberDto>) -> Unit)?,
    calendarLayout: Boolean,
    reminderLayout: Boolean,
    monthView: Boolean,
    gridWindow: CalendarGridWindow?,
    onToggleMonth: (() -> Unit)?,
    todayDate: java.time.LocalDate,
    clock: () -> Long,
    selectionContext: Any?,
    topContent: (@Composable (
        List<EventOut>,
        List<MemberDto>,
        Boolean,
        EventSelection,
        Int,
        (Throwable) -> Boolean,
        MonthRead?,
    ) -> Unit)?,
    onChanged: () -> Unit,
) {
    val fid = owner.familyId
    val editable = owner.editable // read-only viewers get no write affordances
    val scope = rememberCoroutineScope()
    val createMemory = rememberCreateFormMemory(repo, fid, listOf(owner, authorizationGeneration, selectionContext))
    var refresh by createMemory.state("refresh") { 0 }
    var retryingEvents by remember { mutableStateOf(false) }
    var editEvent by remember { mutableStateOf<EventOut?>(null) }
    var addOpen by createMemory.state("open") { false }
    var quickAddMemberId by createMemory.state<String?>("quick-member") { null }
    // Reminders: Add first asks what the reminder is for; its answer is the event form's type.
    var quickAddReminder by createMemory.state<ReminderKind?>("quick-reminder") { null }
    var chooserOpen by remember { mutableStateOf(false) }
    var showAgenda by remember { mutableStateOf(false) }
    var mutationError by remember { mutableStateOf<String?>(null) }
    var mutating by remember { mutableStateOf(false) }
    var selectedEventId by rememberSaveable(
        owner.repository,
        owner.accountId,
        owner.familyId,
        owner.selfMemberId,
        owner.activePersonId,
        owner.role,
        owner.editable,
        owner.day,
        authorizationGeneration,
        selectionContext,
    ) { mutableStateOf<String?>(null) }

    // Reload this screen's events AND notify the caller (bell).
    val bump = { refresh++; onChanged() }
    fun mutate(
        onSuccess: () -> Unit,
        failure: String = "Could not save this event. Try again.",
        block: suspend () -> Unit,
    ) {
        if (mutating) return
        if (OfflineState.offline) {
            mutationError = "Connect to update, delete or reschedule this event."
            return
        }
        mutating = true
        mutationError = null
        scope.launch {
            try {
                // Bounded like every other form write (FormWriteState): the dialogs refuse to
                // dismiss while `mutating`, and OkHttp's socket timers end neither a DNS black hole
                // nor a trickling link. The outcome is unknown, not failed — resolve, reschedule
                // and add carry their Idempotency-Key, so the retry this invites is a replay.
                val done = withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    calendarOwnedRequest(onAuthorizationError) { block() }
                    true
                }
                if (done == null) {
                    mutationError = UNCONFIRMED_WRITE_MESSAGE
                } else {
                    onSuccess()
                    bump()
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (!OfflinePolicy.isSessionRejected(error)) {
                    mutationError = friendlyWriteError(
                        error,
                        failure,
                    )
                }
            } finally {
                mutating = false
            }
        }
    }

    val today = todayDate.toString() // ISO; sorts as string
    val now = if (reminderLayout) rememberMinuteClock(clock) else 0L
    val eventsState = scopedRead(
        identity = listOf(owner, authorizationGeneration, "calendar-events"),
        refresh = refresh,
        retainOnRefreshFailure = true,
    ) {
        try {
            calendarOwnedRequest(onAuthorizationError) { repo.api.events(fid, includeOff = true) }
        } finally {
            retryingEvents = false
        }
    }
    var monthRetry by remember { mutableStateOf(0) }
    val monthRead = gridWindow?.let { window ->
        val state = scopedRead(
            identity = listOf(owner, authorizationGeneration, "calendar-month"),
            refresh = listOf(window, refresh, monthRetry),
        ) {
            calendarOwnedRequest(onAuthorizationError) {
                // Never from the saved copy, which holds only the default read: it would show an
                // old month as empty.
                window to repo.rawApi.events(fid, start = window.start.toString(), end = window.end.toString())
            }
        }
        // A month not read yet must not look empty; a reload of the one on screen says nothing.
        val pending = state.data?.first != window
        MonthRead(state.data?.second, state.loading && pending, state.error != null && pending) { monthRetry++ }
    }
    val membersState = scopedRead(
        identity = listOf(owner, authorizationGeneration, "calendar-members"),
        refresh = Unit,
    ) {
        calendarOwnedRequest(onAuthorizationError) { repo.api.members(fid) }
    }
    val usageState = scopedRead(
        identity = listOf(owner, authorizationGeneration, "calendar-usage"),
        refresh = Unit,
    ) {
        calendarOwnedRequest(onAuthorizationError) { repo.api.usage(fid) }
    }
    // One reading of the roster for [addPerson] and the effect below: a roster that landed in between would pair
    // with the old null person and take the request without opening the form.
    val roster = membersState.data
    val addPerson = roster?.let { quickAddPerson(it, owner.activePersonId, session.defaultPersonId) }
    val focusHandoff = LocalFocusHandoff.current
    val focusRoute = LocalFocusRoute.current
    // Do not consume while the roster is loading/failed: the form needs a valid local person.
    //
    // Consumed on BOTH layouts. The intent used to be read only when `calendarLayout` was true,
    // so arriving on the reminders agenda with an "event" waiting opened no form AND left the key
    // set for whichever screen composed next to pick up. One agenda, one add form, one consumer.
    LaunchedEffect(PendingAdd.target, roster, editable) {
        if (PendingAdd.target == "event" && (!editable || roster != null)) {
            PendingAdd.target = null
            focusHandoff?.destinationClaimed(focusRoute) // as ConsumeQuickAdd: the shell backstop waits
            if (editable && addPerson != null) {
                quickAddMemberId = addPerson.id
                addOpen = true
            } else focusHandoff?.destinationConsumed(focusRoute)
        }
    }
    val events = calendarResult(eventsState)
    // Read with the reminders that are off, so one can be opened by its id. Only Reminders lists them.
    val listed: (EventOut) -> Boolean = { filter(it) && (reminderLayout || !isReminderOff(it)) }
    // Default on (matches the server default) — keeps the agenda forward-looking by
    // dropping past occurrences of recurring "do this" reminders.
    val hidePast = usageState.data?.hide_past_reminders ?: true
    val detailDrafts = remember(owner, authorizationGeneration) { mutableStateMapOf<String, EventDetailDraft>() }
    val detailWrites = detailDrafts.keys.toList().associateWith { id ->
        key(id) { rememberCreateFormWrite(repo, fid, "calendar-detail/$id") }
    }
    val selectedEvent = detailDrafts[selectedEventId]?.event?.takeIf {
        detailWrites[selectedEventId]?.snapshot != null
    } ?: eventsState.data?.firstOrNull { it.id == selectedEventId }
        ?: monthRead?.events?.firstOrNull { it.id == selectedEventId }
    SideEffect {
        // Restore only the ID; every visible detail resolves from the latest successful list.
        if (eventsState.data != null && selectedEventId != selectedEvent?.id) {
            selectedEventId = null
        }
    }
    val twoPane = isTwoPane()
    val openEvent: (EventOut) -> Unit = { event ->
        mutationError = null
        detailDrafts.putIfAbsent(event.id, EventDetailDraft(event))
        selectedEventId = event.id
    }
    val selection = EventSelection(selectedEventId, twoPane, openEvent, bump)
    // A notification (or a `calendar/{memberId}?event=` link) names one event; open it as soon
    // as the list carrying it arrives, and tell the caller so the route can be corrected to the
    // event's real owner. `resolveInitialEvent` clears the pending id even when the event is
    // absent, so a deleted event doesn't re-open the detail on every refresh.
    var pendingInitialEventId by remember(initialEventId) { mutableStateOf(initialEventId) }
    LaunchedEffect(pendingInitialEventId, eventsState.data) {
        val resolution = resolveInitialEvent(pendingInitialEventId, eventsState.data)
        pendingInitialEventId = resolution.pendingEventId
        resolution.event?.let { event ->
            openEvent(event)
            onInitialEventResolved(event)
        }
    }

    val visibleEvents = eventsState.data.orEmpty().filter(listed)
        .filterNot { hidePast && it.status == "scheduled" && it.scheduled_for < today && reminderLapses(it) }
    val overdueCount = visibleEvents.count { it.status == "scheduled" && it.scheduled_for < today }
    val eventWrite = rememberCreateFormWrite(repo, fid, "calendar-event", memory = createMemory)
    val list: @Composable () -> Unit = {
        ScreenColumn(
            title,
            titleVariant = titleVariant,
            intro = if (calendarLayout && eventsState.data != null)
                "${visibleEvents.size} event${if (visibleEvents.size == 1) "" else "s"} · $overdueCount overdue" else intro,
            eyebrow = if (calendarLayout) "Track · Calendar" else "More · System",
            below = if (calendarLayout) ({ headerAction?.invoke(membersState.data.orEmpty()) }) else null,
            trailing = if (calendarLayout) ({
                TextButton(onClick = { onToggleMonth?.invoke() }) {
                    Text(if (monthView) "Agenda view" else "Month view")
                }
            }) else if (reminderLayout && editable) ({
                // An unresolved save reopens as it was left; it can't change its kind.
                TextButton(onClick = { if (eventWrite.snapshot != null) addOpen = true else chooserOpen = true }) { Text("Add") }
            }) else null,
            footer = if (calendarLayout && editable) ({
                Button(
                    onClick = { quickAddMemberId = null; addOpen = true },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                ) { Text(addLabel) }
            }) else null,
        ) {
            if (editable && !calendarLayout && !reminderLayout) {
                OutlinedButton(onClick = { quickAddMemberId = null; addOpen = true }, modifier = Modifier.fillMaxWidth()) {
                    Text(addLabel)
                }
            }
            if (!calendarLayout) headerAction?.invoke(membersState.data.orEmpty())
            topContent?.let { top ->
                val ev = eventsState.data?.filter { reminderLayout || !isReminderOff(it) }
                val mem = membersState.data
                if (ev != null && mem != null) {
                    top(
                        ev,
                        mem,
                        hidePast,
                        selection,
                        authorizationGeneration,
                        onAuthorizationError,
                        monthRead,
                    )
                }
            }
            mutationError?.let { WriteError(it) }
            if (reminderLayout) {
                TextButton(onClick = {
                    if (
                        showAgenda &&
                        selectedEvent != null &&
                        !isReminderScheduleSourceEvent(selectedEvent, today)
                    ) {
                        selectedEventId = null
                    }
                    showAgenda = !showAgenda
                }) {
                    Text(if (showAgenda) "Hide upcoming and past reminders" else "Upcoming and past reminders")
                }
            }
            if (
                calendarLayout &&
                (retryingEvents || (eventsState.data == null && eventsState.error != null))
            ) {
                if (retryingEvents) {
                    MutedText("Loading calendar…")
                } else {
                    WriteError("Couldn't load the calendar. Try again.")
                    Button(
                        shape = RoundedCornerShape(12.dp),
                        onClick = {
                            if (!retryingEvents) {
                                retryingEvents = true
                                refresh++
                            }
                        },
                    ) { Text("Retry calendar") }
                }
            } else {
                // The "Retry calendar" branch above is gated on `calendarLayout`, so it never runs
                // on the REMINDERS screen (`reminderLayout`) — where a failed read meant medication
                // and treatment-infusion reminders vanished into a retry-less error. Same guarded
                // bump, so the two controls cannot double-fire.
                ListState<List<EventOut>>(
                    events,
                    empty = emptyText,
                    // The schedules above say when there are none.
                    emptyContent = if (reminderLayout && !showAgenda) ({}) else null,
                    onRetry = {
                        if (!retryingEvents) {
                            retryingEvents = true
                            refresh++
                        }
                    },
                ) { all ->
                    if (reminderLayout && !showAgenda) return@ListState
                    if (calendarLayout && monthView) return@ListState
                    val shown = all.filter(listed)
                    if (shown.isEmpty()) {
                        MutedText(emptyText)
                        return@ListState
                    }
                    val overdue = shown
                        // On Reminders the server's due instant decides: a 20:00 reminder is
                        // upcoming at 09:00.
                        .filter { if (reminderLayout) isReminderDue(it, now) else it.status == "scheduled" && it.scheduled_for < today }
                        // Hide past reminder occurrences when the unit's setting is on.
                        .filterNot { hidePast && it.scheduled_for < today && reminderLapses(it) }
                        .sortedWith(if (reminderLayout) reminderDueOrder else eventChronologicalOrder)
                    val upcoming = shown
                        .filter { it.status == "scheduled" && if (reminderLayout) !isReminderDue(it, now) else it.scheduled_for >= today }
                        .sortedWith(if (reminderLayout) reminderDueOrder else eventChronologicalOrder)
                    val past = shown.filter { it.status != "scheduled" }
                        .sortedWith(eventChronologicalOrder.reversed())
                    if (overdue.isEmpty() && upcoming.isEmpty() && past.isEmpty()) {
                        MutedText(emptyText)
                    }
                    val names = membersState.data.orEmpty().associate { it.id to it.display_name }
                    RegimenDisplayFeedback((overdue + upcoming + past).any { it.supplement_id != null })
                    EventGroup(
                        overdueLabel,
                        overdue,
                        names,
                        calendarLayout,
                        selectedEventId,
                        twoPane,
                        overdue = true,
                        onOpen = openEvent,
                    )
                    EventGroup(
                        "Upcoming",
                        upcoming,
                        names,
                        calendarLayout,
                        selectedEventId,
                        twoPane,
                        onOpen = openEvent,
                    )
                    EventGroup(
                        "Past",
                        past,
                        names,
                        calendarLayout,
                        selectedEventId,
                        twoPane,
                        onOpen = openEvent,
                    )
                }
            }
        }
    }

    val renderEventDetail: @Composable (EventOut, Boolean) -> Unit = { event, dialog ->
        key(event.id) {
            val detailWrite = detailWrites[event.id] ?: rememberCreateFormWrite(repo, fid, "calendar-detail/${event.id}")
            val draft = detailDrafts[event.id] ?: remember(event.id) { EventDetailDraft(event) }
            SideEffect { if (event.id !in detailDrafts) detailDrafts[event.id] = draft }
            val clearExactSelection = {
                if (selectedEventId == event.id) selectedEventId = null
            }
            // Each target retains its own attempt and draft above the conditional detail pane.
            // Only acknowledgement retires it, so the next occurrence gets a fresh key.
            val resolve: (String) -> Unit = { status ->
                draft.event = event
                detailWrite.runKeyed(repo, fid, event.id, "events/${event.id}/resolve", EventResolve(status, event.scheduled_for),
                    write = { frozen -> repo.api.resolveEvent(frozen.owner.familyId, frozen.owner.subjectId, frozen.requestBody(), frozen.key) },
                    onSuccess = { clearExactSelection(); detailDrafts.remove(event.id); bump() })
            }
            val edit = {
                clearExactSelection()
                mutationError = null
                editEvent = event
            }
            val delete = {
                mutate(clearExactSelection, failure = "Could not delete this event. Try again.") {
                    repo.api.deleteEvent(fid, event.id)
                }
            }
            val reschedule: (String) -> Unit = { date ->
                // Clone the same details onto a new date (mirrors the web reschedule).
                draft.event = event
                detailWrite.runKeyed(repo, fid, event.member_id, "events", rescheduledEventCreate(event, date),
                    write = { frozen -> repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { clearExactSelection(); detailDrafts.remove(event.id); bump() })
            }
            if (dialog) {
                EventDetailDialog(
                    event,
                    today = today,
                    readOnly = !editable,
                    busy = mutating,
                    write = detailWrite, draft = draft, onRetry = { detailWrite.retry() },
                    error = if (editable && OfflineState.offline) "Connect to update, delete or reschedule this event." else mutationError,
                    onResolve = resolve,
                    onEdit = edit,
                    onDelete = delete,
                    onReschedule = reschedule,
                    onReviewed = { bump() },
                    onDismiss = { if (!mutating) clearExactSelection() },
                )
            } else {
                ScreenColumn(LocalRegimenEventDisplay.current(event).title, intro = "Event details") {
                    EventDetailBody(
                        event,
                        today = today,
                        readOnly = !editable,
                        busy = mutating,
                    write = detailWrite, draft = draft, onRetry = { detailWrite.retry() },
                        error = if (editable && OfflineState.offline) "Connect to update, delete or reschedule this event." else mutationError,
                        onResolve = resolve,
                        onEdit = edit,
                        onDelete = delete,
                        onReschedule = reschedule,
                        onReviewed = { bump() },
                    )
                }
            }
        }
    }
    val detail: @Composable () -> Unit = {
        val event = selectedEvent
        if (event == null) {
            CentredState {
                Text("Select an event", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            renderEventDetail(event, false)
        }
    }
    if (twoPane) {
        ListDetailLayout(list = list, detail = detail)
    } else {
        list()
        selectedEvent?.let { renderEventDetail(it, true) }
    }
    if (addOpen || eventWrite.snapshot != null) {
        // The ViewModel retains the frozen attempt in memory across configuration changes.
        key(createMemory) { AddEventDialog(
            open = addOpen,
            members = membersState.data.orEmpty(),
            defaultMemberId = quickAddMemberId ?: addDefaultMemberId,
            defaultType = quickAddReminder?.eventType ?: addDefaultType,
            customReminder = quickAddReminder == ReminderKind.CUSTOM,
            offerScreenings = session.operatorFlag("screening"),
            defaultDate = todayDate.toString(),
            busy = eventWrite.busy,
            error = eventWrite.error,
            write = eventWrite, onRetry = { eventWrite.retry() },
            onDismiss = { if (!mutating) addOpen = false },
            onSave = { create ->
                eventWrite.runKeyed(repo, fid, create.member_id, "events", create,
                    write = { frozen -> repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { addOpen = false; bump() })
            },
        ) }
    }
    // Read-safe: without the people, the dialog offers nothing to choose until they load.
    val people = membersState.data.orEmpty().filter { it.linked_unit_name == null }
    if (chooserOpen) key(people.isEmpty()) { AddReminderDialog(
        repo = repo,
        session = session,
        members = people,
        defaultMemberId = quickAddPerson(people, ActivePerson.memberId, addDefaultMemberId)?.id,
        onAuthorizationError = onAuthorizationError,
        onEvent = { person, kind ->
            chooserOpen = false
            quickAddMemberId = person
            quickAddReminder = kind
            addOpen = true
        },
        onRegimenSaved = { chooserOpen = false; SupplementsRefresh.bump(); bump() },
        onDismiss = { chooserOpen = false },
    ) }
    editEvent?.let { e ->
        AddEventDialog(
            members = membersState.data.orEmpty(),
            defaultMemberId = e.member_id,
            existing = e,
            offerScreenings = session.operatorFlag("screening"),
            busy = mutating,
            error = mutationError,
            onDismiss = { if (!mutating) editEvent = null },
            onSave = { upd ->
                mutate({ editEvent = null }) { repo.api.updateEvent(fid, e.id, upd.toUpdateBody(EVENT_FORM_CLEARS)) }
            },
        )
    }
}

@Composable
private fun EventGroup(
    title: String,
    events: List<EventOut>,
    memberNames: Map<String, String>,
    calendarLayout: Boolean,
    selectedEventId: String? = null,
    selectionEnabled: Boolean = false,
    overdue: Boolean = false,
    onOpen: (EventOut) -> Unit,
) {
    if (events.isEmpty()) return
    if (!calendarLayout) {
        val blocked = rememberBlockedReminders()
        SectionCard(title) {
            events.forEach { e ->
                val off = if (e.event_type == "supplement") blocked.doses else blocked.others
                RowItem(
                    title = LocalRegimenEventDisplay.current(e).title,
                    subtitle = listOfNotNull(if (LocalRegimenEventDisplay.current(e).keptPrivate) "Kept private" else null, if (off && e.status == "scheduled") REMINDER_BLOCKED else eventStatusLabel(e.status), e.event_type.replaceFirstChar { it.uppercase() }, fmtDate(e.scheduled_for), eventTimeLabel(e), reminderTimeNote(e, today()))
                        .joinToString(" · "),
                    onClick = { onOpen(e) },
                    selected = if (selectionEnabled) e.id == selectedEventId else null,
                )
            }
        }
        return
    }
    SectionLabel(title)
    events.forEach { event ->
        SectionCard(
            onClick = { onOpen(event) },
            selected = if (selectionEnabled) event.id == selectedEventId else null,
        ) {
            val fontScale = androidx.compose.ui.platform.LocalDensity.current.fontScale
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                val date = runCatching { java.time.LocalDate.parse(event.scheduled_for) }.getOrNull()
                Column(
                    Modifier.width((38f * fontScale.coerceAtMost(1.5f)).dp).padding(vertical = 4.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Text(date?.let { fmtMonthName(it.monthValue).uppercase(java.util.Locale.ROOT) } ?: "—",
                        style = MaterialTheme.typography.labelSmall)
                    Text(date?.dayOfMonth?.toString()?.padStart(2, '0') ?: "—", style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurface)
                }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(LocalRegimenEventDisplay.current(event).title, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                    if (LocalRegimenEventDisplay.current(event).keptPrivate) MutedText("Kept private")
                    MutedText(listOfNotNull(
                        memberNames[event.member_id], event.location?.takeIf { it.isNotBlank() },
                        eventTimeLabel(event),
                        reminderTimeNote(event, today()),
                    ).joinToString(" · ").ifBlank { fmtDate(event.scheduled_for) })
                    // Tags move under the text when enlarged, so the event title retains usable width.
                    if (fontScale > 1.3f && (overdue || event.status != "scheduled")) {
                        StatusTag(if (overdue) "Overdue" else eventStatusLabel(event.status),
                            if (overdue) Tone.CLAY else if (event.status == "completed") Tone.SAGE else Tone.MUTED)
                    }
                }
                if (fontScale <= 1.3f && (overdue || event.status != "scheduled")) {
                    StatusTag(if (overdue) "Overdue" else eventStatusLabel(event.status),
                        if (overdue) Tone.CLAY else if (event.status == "completed") Tone.SAGE else Tone.MUTED)
                } else if (event.status == "scheduled" && !overdue) {
                    Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = null)
                }
            }
        }
    }
}
