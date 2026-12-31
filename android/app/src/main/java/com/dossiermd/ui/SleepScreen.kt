package com.dossiermd.ui

import androidx.activity.compose.BackHandler
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.ResponseBody.Companion.toResponseBody
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.geometry.Offset
import com.dossiermd.data.AppGson
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.readFact
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.SleepEntryCreate
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.SleepEntryUpdate
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.toBody
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.design.OutlinedTextField
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch

@Composable
fun SleepScreen(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    preselectMemberId: String? = null,
    // A "log your sleep" reminder deep-links here with log=true to open the logger directly.
    openLogger: Boolean = false,
) {
    val editable = canEdit(session)
    val requestedMemberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId
    var loggerAutoOpened by rememberSaveable(openLogger) { mutableStateOf(false) }
    androidx.compose.runtime.key(
        repo,
        session.me.id,
        session.activeFamilyId,
        session.selfMemberId,
        requestedMemberId,
        session.role,
        editable,
    ) {
        SleepAuthorizationOwner(
            repo = repo,
            session = session,
            requestedMemberId = requestedMemberId,
            openLogger = openLogger && !loggerAutoOpened,
            onLoggerAutoOpened = { loggerAutoOpened = true },
        )
    }
}

private suspend fun <T> sleepOwnedRequest(
    onAuthorizationError: (Throwable) -> Boolean,
    request: suspend () -> T,
): T = try {
    request().also { kotlinx.coroutines.currentCoroutineContext().ensureActive() }
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    kotlinx.coroutines.currentCoroutineContext().ensureActive()
    onAuthorizationError(error)
    throw error
}

@Composable
private fun SleepAuthorizationOwner(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    requestedMemberId: String?,
    openLogger: Boolean,
    onLoggerAutoOpened: () -> Unit,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val requestGeneration = authorizationGeneration
    val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
        val rejected = OfflinePolicy.isSessionRejected(error)
        if (rejected && requestGeneration == authorizationGeneration) {
            authorizationFailure = error to System.currentTimeMillis()
            authorizationGeneration++
        }
        rejected
    }
    // A capture-first sender can reject after its editor has closed. Keep the existing
    // authorization cut, and consume each refusal once so an explicit read retry is possible.
    val captures = rememberPendingCaptures(repo, session.activeFamilyId, session.me.id).writes
    val seenRefusals = remember { mutableSetOf<String>() }
    LaunchedEffect(captures) {
        captures.filter { it.kind == "sleep" && it.familyId == session.activeFamilyId && it.failureStatus in setOf(401, 403) }
            .firstOrNull { seenRefusals.add(it.idempotencyKey) }?.let { refused ->
                rejectIfUnauthorized(retrofit2.HttpException(retrofit2.Response.error<Any>(refused.failureStatus!!,
                    "{}".toResponseBody("application/json".toMediaType()))))
            }
    }
    val rejection = authorizationFailure
    if (rejection != null) {
        SleepAuthorizationError(rejection) { authorizationFailure = null }
    } else {
        androidx.compose.runtime.key(authorizationGeneration) {
            ScopedSleepScreen(
                repo = repo,
                session = session,
                requestedMemberId = requestedMemberId,
                openLogger = openLogger,
                onLoggerAutoOpened = onLoggerAutoOpened,
                authorizationGeneration = authorizationGeneration,
                onAuthorizationError = rejectIfUnauthorized,
            )
        }
    }
}

@Composable
private fun SleepAuthorizationError(
    rejection: Pair<Throwable, Long>,
    onRetry: () -> Unit,
) {
    ScreenColumn(
        "Sleep",
        eyebrow = "Track · Sleep",
    ) {
        ListReadError(
            "Could not load sleep",
            "Access to these sleep records was rejected. Retry before showing protected health data again.",
            rejection.first,
            rejection.second,
            onRetry = onRetry,
        )
    }
}

@Composable
private fun ScopedSleepScreen(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    requestedMemberId: String?,
    openLogger: Boolean,
    onLoggerAutoOpened: () -> Unit,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }

    val membersState by load(
        listOf(repo, session.me.id, fid, session.role, editable, authorizationGeneration, "sleep-members"),
    ) {
        sleepOwnedRequest(onAuthorizationError) { repo.api.members(fid) }
    }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val members = (membersState?.getOrNull()) ?: emptyList()

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    val memberId = requestedMemberId ?: members.firstOrNull()?.id
    if (memberId == null) {
        ScreenColumn("Sleep", eyebrow = "Track · Sleep") {
            ListState(membersState, empty = "No people available.") { }
        }
        return
    }

    // Whose night the new-night form is for: this page's person until the form's picker names
    // another. Each person has their own attempt, so one unconfirmed night never blocks another's.
    var loggerMemberId by rememberSaveable(memberId) { mutableStateOf(memberId) }
    var savedForOther by remember(memberId) { mutableStateOf<String?>(null) }
    val carried = remember(memberId) { arrayOfNulls<Map<String, Any?>>(1) }
    val sleepMemory = rememberCreateFormMemory(repo, fid, listOf(loggerMemberId, "add-sleep"))
    val sleepWrite = rememberCreateFormWrite(repo, fid, "add-sleep", memory = sleepMemory)
    var showAdd by remember(sleepMemory) {
        val typed = carried[0]
        carried[0] = null
        typed?.let(sleepMemory::adopt)
        sleepMemory.state("open") { false }.also { if (typed != null) it.value = true }
    }
    // The next opening is for this page's person again.
    LaunchedEffect(showAdd) { if (showAdd) savedForOther = null else loggerMemberId = memberId }
    LaunchedEffect(openLogger, editable, memberId) {
        if (openLogger && editable) {
            onLoggerAutoOpened()
            showAdd = true
        }
    }
    // The bottom-bar "＋" routes here with PendingAdd.target = "sleep"; without consuming it the
    // user landed on a static page and the stale target lingered. Twin: iOS .consumeQuickAdd("sleep").
    ConsumeQuickAdd("sleep") { resolve ->
        if (editable) {
            showAdd = true
            resolve(QuickAddResolution.Opened)
        } else resolve(QuickAddResolution.Declined)
    }
    // Tapping a night opens THAT night — its own bedtime/wake, latency, efficiency, stages and
    // notes — with edit and delete as actions inside it. sleep_start/sleep_end are stored per
    // night and were only ever averaged into the schedule card. Twin: viewer NightDetail.
    var selectedNightId by rememberSaveable(
        repo,
        session.me.id,
        fid,
        memberId,
        session.role,
        editable,
        authorizationGeneration,
    ) { mutableStateOf<String?>(null) }
    // Editing opens the logger prefilled, in EDIT mode (PATCH). Delete lives in the row's
    // overflow and in the detail sheet, so a row tap is never destructive.
    var editing by remember { mutableStateOf<SleepEntryOut?>(null) }
    var toDelete by remember { mutableStateOf<SleepEntryOut?>(null) }
    var saveError by remember { mutableStateOf<String?>(null) }
    var saving by remember { mutableStateOf(false) }
    val deleteWrite = rememberFormWrite(listOf(fid, memberId, "delete-sleep"))
    // The id from a 409 on create — that night is already logged, so we offer it for editing.
    var conflictId by remember { mutableStateOf<String?>(null) }
    // ONE window drives the whole page (summary, trend AND schedule). It used to be three
    // independent windows behind two selectors. Twin: web SleepPage.
    var range by remember { mutableStateOf(DEFAULT_RANGE) }
    // Reminders use the calendar/events infra; bump to refetch after create/clear.
    var reminderRefresh by remember { mutableStateOf(0) }
    // Bump to retry the overnight HR/SpO2 reads (the sensor sleep-quality card) after a failure,
    // without re-fetching the whole entries list via `refresh`.
    var holisticRefresh by remember { mutableStateOf(0) }

    // Fetch just the selected window's nights (twin of web `rangeFetchBounds`): a preset or
    // "All" sends only a start, so the server returns [start, latest] instead of silently
    // clipping to its default 366-night window — which is what made "1Y" and "All" a lie.
    val (winStart, winEnd) = rangeBounds(range)
    val fetchStart = winStart?.toString() ?: "1900-01-01"
    val fetchEnd = if (range.preset == "custom") winEnd.toString() else null
    val entriesState by load(
        listOf(repo, session.me.id, fid, memberId, session.role, editable, authorizationGeneration, refresh, range),
    ) {
        sleepOwnedRequest(onAuthorizationError) {
            repo.api.sleepEntries(fid, memberId, start = fetchStart, end = fetchEnd)
        }
    }
    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    val pendingWrites = captureRead.writes
    val sleepProjection = remember(fid, session.me.id, memberId, range) { com.dossiermd.data.offline.PendingProjection<SleepEntryOut>() }
    OnCaptureConfirmed(pendingWrites, fid, setOf("sleep")) { refresh++ }
    val unconfirmedSleep = com.dossiermd.data.offline.projectSleep(emptyList(), pendingWrites.filter { it.confirmedId == null }, fid, memberId)
        .any { it.night_of >= fetchStart && (fetchEnd == null || it.night_of <= fetchEnd) }
    val sleepBaseline = sleepProjection.baseline(entriesState?.getOrNull(), !captureRead.ready || unconfirmedSleep, entriesState?.isFailure == true)
    val savedEntries = sleepBaseline.orEmpty()
    val pendingSleep = sleepProjection.update(pendingWrites, savedEntries.map { it.id }.toSet())
    val allEntries = com.dossiermd.data.offline.projectSleep(savedEntries, pendingSleep, fid, memberId)
        .filter { !it.id.startsWith("pending:") || (it.night_of >= fetchStart && (fetchEnd == null || it.night_of <= fetchEnd)) }
    val refusedSleep = pendingWrites.filter { write ->
        write.familyId == fid && write.kind == "sleep" && write.failureStatus != null &&
            runCatching { AppGson.fromJson(write.bodyJson, SleepEntryCreate::class.java).member_id == memberId }.getOrDefault(false)
    }
    val selectedNight = allEntries.firstOrNull { it.id == selectedNightId }
    LaunchedEffect(entriesState, selectedNightId) {
        if (entriesState?.isSuccess == true && selectedNightId != null && selectedNight == null) {
            selectedNightId = null
        }
    }
    val eventsState by load(
        listOf(repo, session.me.id, fid, memberId, session.role, editable, authorizationGeneration, reminderRefresh),
    ) {
        // The ones turned off too: a second one is never offered beside them.
        sleepOwnedRequest(onAuthorizationError) { repo.api.events(fid, memberId, includeOff = true) }
    }

    // Holistic (sensor-based) quality for the most recent WEARABLE night in view — a night with a
    // real sleep_start/end from a device/health_app. We fetch overnight HR + SpO2 at full
    // resolution for just that ~8-hour window (one boundary open per metric), then score
    // client-side. Wearable-gated: a manual/quick-logged night has no window, so nothing loads.
    val holisticNight = allEntries
        .sortedByDescending { it.night_of }
        .firstOrNull { (it.source == "device" || it.source == "health_app") && nightWindow(it) != null }
    // The night-detail hero's 28-day baseline. Two guards, not one:
    //  - `covers28Days`: the summary-window chip's own fetch (`winStart`/`allEntries`, above) must
    //    itself reach back at least 28 days, or a 7D/14D selection would silently narrow the
    //    average while the sentence still claims "28-day". (A second, chip-independent fetch was
    //    tried first — same `sleepEntries` endpoint, so "cheap" in isolation — but several
    //    authorization/race tests in SleepAdaptiveTest key call ORDER and COUNT of that exact
    //    method, and a second concurrent caller desyncs which call they intercept. Gating on the
    //    already-fetched window avoids a second call entirely.)
    //  - `distinctNights(...) >= MIN_BASELINE_NIGHTS`: below that this isn't a baseline, it's "the
    //    handful you happened to log" — same reasoning as `shortNightThreshold`'s own floor.
    // Either guard failing hides the sentence rather than showing a narrower or thinner claim.
    val covers28Days = winStart == null || !winStart.isAfter(todayDate().minusDays(27))
    val baselineWindow = sleepWindow(allEntries, 28L)
    val avgDuration28d = if (covers28Days && summarise(baselineWindow).eligibleNights >= MIN_BASELINE_NIGHTS) {
        avgSleepMetric(baselineWindow, SLEEP_METRICS.first { it.key == "duration" })
    } else {
        null
    }
    val overnightHr by load(listOf(listOf(repo, session.me.id, fid, memberId, session.role, authorizationGeneration, holisticRefresh, "sleep-hr-" + (holisticNight?.id ?: "none")), displayZone().id),
    ) {
        val n = holisticNight
        if (n == null) emptyList()
        else sleepOwnedRequest(onAuthorizationError) {
            measurementRequestBounds(start = n.sleep_start, end = n.sleep_end, tz = null).let { measurementBounds -> repo.api.measurements(fid, memberId = memberId, metricType = "heart_rate",
                start = measurementBounds.start, end = measurementBounds.end, tz = measurementBounds.tz) }
        }
    }
    val overnightSpo2 by load(listOf(listOf(repo, session.me.id, fid, memberId, session.role, authorizationGeneration, holisticRefresh, "sleep-spo2-" + (holisticNight?.id ?: "none")), displayZone().id),
    ) {
        val n = holisticNight
        if (n == null) emptyList()
        else sleepOwnedRequest(onAuthorizationError) {
            measurementRequestBounds(start = n.sleep_start, end = n.sleep_end, tz = null).let { measurementBounds -> repo.api.measurements(fid, memberId = memberId, metricType = "oxygen_saturation",
                start = measurementBounds.start, end = measurementBounds.end, tz = measurementBounds.tz) }
        }
    }
    val holistic = holisticNight?.let { n ->
        nightWindow(n)?.let {
            // Read-safe: overnight readings add to the score, which states what it covers.
            holisticSleepQualityFromReadings(n,(overnightHr?.getOrNull()).orEmpty(),(overnightSpo2?.getOrNull()).orEmpty())
        }
    }
    // Distinct from "not enough sensor data" (holistic == null with both reads succeeding): a
    // genuine fetch failure on either signal must say so, not silently drop the whole card.
    val holisticReadFailed = holisticNight != null &&
        (overnightHr?.isFailure == true || overnightSpo2?.isFailure == true)

    // The night-detail Overnight row (wake-ups / resting heart rate / breaths per
    // minute) needs THIS opened night's own overnight sensors, not just the
    // single most-recent wearable night scored above — an older night's own vitals never
    // showed even when they existed. Scoped to whichever night is open, wearable-gated the
    // same way as the holistic card.
    val openedWindow = selectedNight?.takeIf { it.source == "device" || it.source == "health_app" }
        ?.let { nightWindow(it) }
    val openedHr by load(listOf(listOf(repo, session.me.id, fid, memberId, session.role, authorizationGeneration, holisticRefresh, "night-hr-" + (selectedNight?.id ?: "none")), displayZone().id),
    ) {
        val n = selectedNight
        if (n == null || openedWindow == null) emptyList()
        else sleepOwnedRequest(onAuthorizationError) {
            measurementRequestBounds(start = n.sleep_start, end = n.sleep_end, tz = null).let { measurementBounds -> repo.api.measurements(fid, memberId = memberId, metricType = "heart_rate", start = measurementBounds.start, end = measurementBounds.end, tz = measurementBounds.tz) }
        }
    }
    val openedSpo2 by load(listOf(listOf(repo, session.me.id, fid, memberId, session.role, authorizationGeneration, holisticRefresh, "night-spo2-" + (selectedNight?.id ?: "none")), displayZone().id),
    ) {
        val n = selectedNight
        if (n == null || openedWindow == null) emptyList()
        else sleepOwnedRequest(onAuthorizationError) {
            measurementRequestBounds(start = n.sleep_start, end = n.sleep_end, tz = null).let { measurementBounds -> repo.api.measurements(fid, memberId = memberId, metricType = "oxygen_saturation", start = measurementBounds.start, end = measurementBounds.end, tz = measurementBounds.tz) }
        }
    }
    val openedResp by load(listOf(listOf(repo, session.me.id, fid, memberId, session.role, authorizationGeneration, holisticRefresh, "night-resp-" + (selectedNight?.id ?: "none")), displayZone().id),
    ) {
        val n = selectedNight
        if (n == null || openedWindow == null) emptyList()
        else sleepOwnedRequest(onAuthorizationError) {
            measurementRequestBounds(start = n.sleep_start, end = n.sleep_end, tz = null).let { measurementBounds -> repo.api.measurements(fid, memberId = memberId, metricType = "respiratory_rate", start = measurementBounds.start, end = measurementBounds.end, tz = measurementBounds.tz) }
        }
    }
    val openedQuality = selectedNight?.let { n ->
        openedWindow?.let {
            // Read-safe: overnight readings add to the score, which states what it covers.
            holisticSleepQualityFromReadings(n,(openedHr?.getOrNull()).orEmpty(),(openedSpo2?.getOrNull()).orEmpty())
        }
    }
    // Average, not min — "breaths per minute" is a steady overnight rate, not a dip.
    val openedBreathsPerMin = openedWindow?.let { win ->
        // Read-safe: overnight readings add to the score, which states what it covers.
        val samples = samplesInWindow((openedResp?.getOrNull()).orEmpty(), win)
        if (samples.isEmpty()) null else samples.map { it.value }.average()
    }

    val targetMin = sleepTargetMin(members.firstOrNull { it.id == memberId })
    val twoPane = isTwoPane()
    fun selectRange(next: TimeRangeSel) {
        if (next == range) return
        selectedNightId = null
        editing = null
        toDelete = null
        saveError = null
        deleteWrite.clear()
        conflictId = null
        range = next
    }
    val listPane: @Composable () -> Unit = {
        // No `below`: an explicit `null` header row — the range lives on the
        // overview card that owns the chart it changes, and there is no sibling-tracker row any
        // more (the Trends library replaced it). Falls back to the shell's ambient slot (the
        // person chip), same as every other Trends leaf.
        ScreenColumn("Sleep", eyebrow = "Track · Sleep") {
            savedForOther?.let {
                Text(it, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            }
        
            refusedSleep.forEach { write ->
                    val night = runCatching { AppGson.fromJson(write.bodyJson, SleepEntryCreate::class.java).night_of }.getOrDefault("")
                    val existingId = write.failureBody?.let(::sleepConflictEntryId)
                    RefusedCaptureReceipt(repo, write, "Sleep refused: ${fmtDate(night)}", "night",
                        reviewLabel = if (existingId != null) "Review existing night" else null,
                        onReview = existingId?.let { id -> { conflictId = id; refresh++ } })
                }
            ListState(
                if (sleepBaseline != null || allEntries.isNotEmpty()) Result.success(allEntries) else entriesState,
                empty = "No sleep entries yet.",
                emptyContent = {
                    BlurredPreview(
                        title = "No sleep logged yet",
                        description = "Log a night to start tracking your sleep — duration, quality and trends appear like the preview behind this.",
                        sample = SampleKind.CHART,
                    )
                },
                onRetry = { refresh++ },
            ) { all: List<SleepEntryOut> ->
                val sorted = all.sortedByDescending { it.night_of }
                val window = sleepWindow(sorted, range)
                if (window.any { it.id.startsWith("pending:") }) MutedText("Includes nights saved on this device · Pending sync")
                if (sleepBaseline == null) MutedText("Saved sleep history unavailable; summaries cover only pending nights.")

                SleepOverviewCard(
                    window,
                    range,
                    onRangeChange = ::selectRange,
                    headline = sleepHeadline(window, targetMin),
                    targetMin = targetMin,
                )

                if (editable) {
                    Button(
                        onClick = { showAdd = true },
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(12.dp),
                    ) {
                        Text("Log sleep")
                    }
                }



                // holistic is derived from holisticNight, so checking both was redundant.
                holisticNight?.let { night ->
                    sensorExclusionNote(overnightHr.readFact(), overnightSpo2.readFact())?.let { note ->
                        SectionCard("Sleep corroboration") { if(holistic == null) MutedText("Sleep corroboration unavailable"); MutedText(note) }
                    }
                    when {
                        holistic != null -> HolisticSleepCard(holistic, night.night_of)
                        // A transient read failure looks identical to "no sensor data" unless it
                        // says so — this is the one card on the screen that used to fail silently.
                        holisticReadFailed -> SectionCard(
                            title = "Sensor sleep quality · ${fmtDate(night.night_of).ifBlank { night.night_of }}",
                        ) {
                            SectionReadError(
                                "This night's sensor readings couldn't be loaded, so sleep quality isn't shown.",
                                onRetry = { holisticRefresh++ },
                            )
                        }
                    }
                }

                NightlyJournalCard(
                    sorted = sorted,
                    selectionEnabled = twoPane,
                    selectedId = selectedNightId,
                    onOpen = { selectedNightId = it.id },
                    onEdit = if (editable) ({ editing = it }) else null,
                    onDelete = if (editable) ({ target ->
                        if (selectedNightId == target.id) selectedNightId = null
                        toDelete = target
                    }) else null,
                )

                SleepScheduleCard(window)
            }

            // Reminders are the foot row, below everything the range shows.
            if (editable) {
                var remindersOpen by remember { mutableStateOf(false) }
                // Read-safe: the summary says "Couldn't check" on a failed read.
                val activeReminders = (eventsState?.getOrNull()).orEmpty()
                    .filter { it.event_type == "sleep" && it.status == "scheduled" }
                // "On"/"Off" is a claim about what's scheduled — only a landed read backs it.
                // Pending and failed reads say so instead (never "Off"), and the row stays
                // tappable either way: opening the card gives its own retry.
                val remindersSummary = when {
                    eventsState == null -> "Loading…"
                    eventsState?.isFailure == true -> "Couldn't check"
                    activeReminders.any { it.remind } -> "On"
                    else -> "Off"
                }
                SectionCard {
                    RowItem(
                        title = "Reminders",
                        subtitle = remindersSummary,
                        onClick = { remindersOpen = !remindersOpen },
                        showDivider = false,
                    )
                }
                androidx.compose.runtime.key(
                    session.me.id,
                    fid,
                    memberId,
                    authorizationGeneration,
                ) {
                    SleepReminderCard(
                        open = remindersOpen,
                        repo = repo, familyId = fid,
                        onCreated = { reminderRefresh++ },
                        existing = activeReminders,
                        onCreate = { frozen ->
                            sleepOwnedRequest(onAuthorizationError) {
                                repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key)
                            }
                        },
                        onClear = { event ->
                            sleepOwnedRequest(onAuthorizationError) {
                                repo.api.deleteEvent(fid, event.id)
                            }
                            reminderRefresh++
                        },
                        onTurnOn = { event ->
                            sleepOwnedRequest(onAuthorizationError) {
                                repo.api.updateEvent(fid, event.id, remindBody(true))
                            }
                            reminderRefresh++
                        },
                        memberId = memberId,
                    )
                }
            }
        }
    }

    val detailPane: @Composable () -> Unit = {
        val entry = selectedNight
        if (entry == null) {
            CentredState {
                Text("Select a night", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            androidx.compose.runtime.key(entry.id) {
                SleepNightDestination(
                    entry = entry,
                    avgDurationMin28d = avgDuration28d,
                    targetMin = targetMin,
                    restingHr = openedQuality?.hrMin,
                    breathsPerMin = openedBreathsPerMin,
                    sensorNote = sensorExclusionNote(openedHr.readFact(), openedSpo2.readFact(), openedResp.readFact())?.let { if(openedQuality == null) "Sleep corroboration unavailable · $it" else it },
                    onEdit = if (editable && !entry.id.startsWith("pending:")) ({
                        selectedNightId = null
                        editing = entry
                    }) else null,
                    onDelete = if (editable && !entry.id.startsWith("pending:")) ({
                        selectedNightId = null
                        toDelete = entry
                    }) else null,
                    onDismiss = null,
                )
            }
        }
    }

    if (twoPane) {
        ListDetailLayout(list = listPane, detail = detailPane)
    } else {
        val entry = selectedNight
        if (entry == null) {
            listPane()
        } else {
            SleepNightDestination(
                entry = entry,
                avgDurationMin28d = avgDuration28d,
                targetMin = targetMin,
                restingHr = openedQuality?.hrMin,
                breathsPerMin = openedBreathsPerMin,
                sensorNote = sensorExclusionNote(openedHr.readFact(), openedSpo2.readFact(), openedResp.readFact())?.let { if(openedQuality == null) "Sleep corroboration unavailable · $it" else it },
                onEdit = if (editable && !entry.id.startsWith("pending:")) ({
                    selectedNightId = null
                    editing = entry
                }) else null,
                onDelete = if (editable && !entry.id.startsWith("pending:")) ({
                    selectedNightId = null
                    toDelete = entry
                }) else null,
                onDismiss = { selectedNightId = null },
            )
        }
    }

    if (showAdd || editing != null) {
        SleepEntryDialog(
            memberId = if (editing == null) loggerMemberId else memberId,
            memberName = members.firstOrNull { it.id == if (editing == null) loggerMemberId else memberId }?.display_name.orEmpty(),
            // A profile linked to another family is logged there.
            members = members.filter { it.linked_unit_name == null || it.id == memberId },
            onMemberChange = { id ->
                // A night already sent stays with its person: only a draft goes along.
                carried[0] = if (sleepMemory.holdsAttempt()) emptyMap() else sleepMemory.fields()
                showAdd = false
                loggerMemberId = id
            },
            existing = editing,
            error = if (editing == null) sleepWrite.error else saveError,
            busy = if (editing == null) sleepWrite.busy else saving,
            createWrite = if (editing == null) sleepWrite else null,
            memory = if (editing == null) sleepMemory else null,
            onDismiss = { if (!saving && !sleepWrite.busy) { showAdd = false; editing = null; saveError = null } },
            onCreate = { create ->
                sleepWrite.runKeyed(sleepWrite.snapshotFor(repo, fid, loggerMemberId, "sleep-entries", create),
                    write = { frozen ->
                        try {
                            repo.logSleep(frozen.owner.familyId, frozen.decoded<SleepEntryCreate>(), idempotencyKey = frozen.key)
                        } catch (refused: retrofit2.HttpException) {
                            // One night per person: a live 409 hands back the night already logged,
                            // offered as an edit (TWIN: iOS SleepScreen dispatchNight, web
                            // AddSleepDialog). The refused attempt stays reviewable. Another person's
                            // nights are not on this page, so their form stays open on the refusal.
                            if (refused.code() == 409 && frozen.owner.subjectId == memberId) {
                                refused.response()?.errorBody()?.source()?.peek()?.readUtf8()
                                    ?.let(::sleepConflictEntryId)?.let { id -> showAdd = false; conflictId = id }
                            }
                            throw refused
                        }
                    },
                    onSuccess = { outcome ->
                        val name = members.firstOrNull { it.id == loggerMemberId }?.display_name
                        savedForOther = if (loggerMemberId == memberId || name == null) null
                            else if (outcome == com.dossiermd.data.QuickLogOutcome.SAVED_OFFLINE) "Sleep saved offline for $name."
                            else "Sleep saved for $name."
                        showAdd = false; sleepMemory.clearForm(); refresh++
                    })
            },
            onUpdate = { entryId, patch ->
                if (!saving) {
                    saving = true
                    scope.launch {
                        try {
                            saveError = null
                            runCatching {
                                sleepOwnedRequest(onAuthorizationError) {
                                    // Gson's request converter drops JsonNull members. Preserve the
                                    // explicit clock-time clears when changing to duration-only sleep.
                                    repo.api.updateSleep(fid, entryId, patch.toString().toRequestBody("application/json".toMediaType()))
                                }
                            }.fold(
                                onSuccess = { editing = null; refresh++ },
                                onFailure = { e ->
                                    if (e is CancellationException) throw e
                                    if (OfflinePolicy.isSessionRejected(e)) return@fold
                                    val body = runCatching {
                                        (e as? retrofit2.HttpException)?.response()?.errorBody()?.string()
                                    // Read-safe: an error body, not a read; blank falls back to the general message.
                                    }.getOrNull().orEmpty()
                                    saveError = sleepErrorMessage(body, "Couldn't save that night.")
                                },
                            )
                        } finally { saving = false }
                    }
                }
            },
        )
    }


    conflictId?.let { id ->
        val clashing = allEntries.firstOrNull { it.id == id }
        AlertDialog(
            onDismissRequest = { conflictId = null },
            title = { Text("That night is already logged") },
            text = {
                Text(
                    if (clashing != null) {
                        "You've already logged ${fmtDate(clashing.night_of).ifBlank { clashing.night_of }}. " +
                            "Edit that night instead of adding a second one?"
                    } else {
                        "That night is already logged. Find it in the nightly journal to edit it."
                    },
                )
            },
            confirmButton = {
                TextButton(
                    onClick = { conflictId = null; clashing?.let { editing = it } },
                    enabled = clashing != null,
                ) { Text("Edit that night") }
            },
            dismissButton = {
                TextButton(onClick = { conflictId = null }) { Text("Cancel") }
            },
        )
    }

    toDelete?.let { entry ->
        // A failed delete says so and keeps the confirmation open; the row never silently
        // reappears after a refresh.
        ConfirmDialog(
            title = "Delete sleep entry?",
            body = "This will remove the night logged for ${fmtDate(entry.night_of).ifBlank { entry.night_of }}.",
            confirmLabel = "Delete",
            destructive = true,
            busy = deleteWrite.busy,
            error = deleteWrite.error,
            onDismiss = { if (!deleteWrite.busy) { toDelete = null; deleteWrite.clear() } },
            onConfirm = {
                deleteWrite.run(
                    "Couldn't remove that night.",
                    write = { sleepOwnedRequest(onAuthorizationError) { repo.api.deleteSleep(fid, entry.id) } },
                    onSuccess = {
                        toDelete = null
                        if (selectedNightId == entry.id) selectedNightId = null
                        refresh++
                    },
                )
            },
        )
    }
}

/** The already-logged entry's id from a 409 body — its `detail` object carries `entry_id`,
 *  so the client can offer that night for editing instead of failing silently. */
private fun sleepConflictEntryId(body: String): String? = runCatching {
    org.json.JSONObject(body).optJSONObject("detail")
        ?.optString("entry_id")
        ?.takeIf { it.isNotBlank() }
}.getOrNull()

/** The server's own message out of an error body, else [fallback]. Reads the body through the
 *  shared [serverDetail] so a sleep rejection says exactly what the same rejection says anywhere
 *  else in the app — this used to be a second, narrower copy of that parser. */
private fun sleepErrorMessage(body: String, fallback: String): String = serverDetail(body) ?: fallback

// ---------------------------------------------------------------------------
// Shared sleep compute — the single source of truth for window filtering,
// per-metric extraction, averages, the schedule (bedtime/wake + consistency),
// and duration formatting. Reused by the Sleep screen AND the person-screen
// Sleep section (PersonSleepCard) so the math never diverges.
// ---------------------------------------------------------------------------

/**
 * The nights inside the last [days] CALENDAR days, newest-first. Inclusive of BOTH ends:
 * `days = 7` ending 2026-07-10 spans 07-04..07-10 — the cutoff is `today - (days - 1)`,
 * not `today - days`, which quietly made "30D" thirty-one days.
 * TWIN: web `sleepWindow` in `web/src/lib/sleep.ts`, iOS `Screens/SleepScreen.swift`.
 */
fun sleepWindow(
    entries: List<SleepEntryOut>,
    days: Long,
    today: java.time.LocalDate = todayDate(),
): List<SleepEntryOut> {
    val cutoff = today.minusDays(days - 1)
    return entries
        .filter {
            runCatching { java.time.LocalDate.parse(it.night_of) in cutoff..today }.getOrElse { true }
        }
        .sortedByDescending { it.night_of }
}

/** Entries whose night falls within the shared time-range selection, newest-first. */
fun sleepWindow(entries: List<SleepEntryOut>, range: TimeRangeSel): List<SleepEntryOut> =
    entries.filter { inRangeInstant(it.night_of, range) }.sortedByDescending { it.night_of }

/** How many distinct calendar nights these entries cover (a night logged twice counts once).
 *  Every "nights logged" count uses this — a double-tap, or a wearable syncing a night the
 *  user typed in, must not read as two nights. TWIN: web `distinctNights`. */
fun distinctNights(entries: List<SleepEntryOut>): Int = entries.mapTo(HashSet()) { it.night_of }.size

/** The nightly numeric series a sleep chart can plot. */
data class SleepMetric(
    val key: String,
    val label: String,
    val unit: String,
    /** One night's value in the metric's STORAGE unit (minutes for duration/latency), or null.
     *  Keep this raw: [avgSleepMetric] averages it, so baking the chart conversion in here
     *  makes the average differ from its web twin. */
    val extract: (SleepEntryOut) -> Double?,
    /** Storage value → the number the chart plots (duration: minutes → hours). */
    val toChart: (Double) -> Double = { it },
    /** Titled Y axis for the trend chart. Every metric needs one — `unit` is "" for
     *  awakenings/nocturia, which left those two plotting with no Y title at all. */
    val axisLabel: String,
)

/** Sleep instants are strict; legacy naive timestamps mean UTC, as in the server core.
 * TWIN: web sleep.ts sleepInstant ↔ iOS SleepScreen.swift sleepInstant. */
internal fun sleepInstant(iso: String): Long? = runCatching {
    java.time.OffsetDateTime.parse(iso).toInstant().toEpochMilli()
}.recoverCatching {
    java.time.LocalDateTime.parse(iso).toInstant(java.time.ZoneOffset.UTC).toEpochMilli()
}.getOrNull()

// TWIN: web/src/lib/sleep.ts ↔ iOS Screens/SleepScreen.swift; literal vectors in all three twin suites.
fun inBedMinutes(e: SleepEntryOut): Double? {
    val win = nightWindow(e) ?: return null
    return ((win.end - win.start) / 60000.0).takeIf { it > 0 && it <= 1440 }
}

fun eligibleAsleepMinutes(e: SleepEntryOut): Double? {
    if (e.duration_basis != "device" && e.duration_basis != "reported") return null
    val v = e.duration_min?.takeIf { it.isFinite() && it > 0 && it <= 1440 } ?: return null
    val span = inBedMinutes(e)
    return v.takeIf { span == null || it <= span }
}

fun sleepDurationLabel(e: SleepEntryOut): String? = when (e.duration_basis) {
    "device" -> "Recorded asleep"
    "reported" -> "Reported asleep"
    else -> null
}

fun sleepDurationText(e: SleepEntryOut): String {
    val label = sleepDurationLabel(e)
    return if (label != null && e.duration_min != null) "$label ${fmtDuration(e.duration_min)}"
        else inBedMinutes(e)?.let { "Time in bed ${fmtDuration(it)}" } ?: "Asleep time not recorded"
}

fun sleepDurationMetric(entries: List<SleepEntryOut>): SleepMetric = SLEEP_METRICS.first {
    it.key == if (entries.any { e -> eligibleAsleepMinutes(e) != null }) "duration" else "in_bed"
}

data class SleepSummary(
    val duration: Double?, val eligibleNights: Int, val inBedDuration: Double?, val inBedNights: Int,
    val quality: Double?, val latency: Double?, val awakenings: Double?, val nocturia: Double?, val nightsLogged: Int,
)

fun summarise(entries: List<SleepEntryOut>): SleepSummary = SleepSummary(
    duration = entries.mapNotNull(::eligibleAsleepMinutes).takeIf { it.isNotEmpty() }?.average(),
    eligibleNights = distinctNights(entries.filter { eligibleAsleepMinutes(it) != null }),
    inBedDuration = entries.mapNotNull(::inBedMinutes).takeIf { it.isNotEmpty() }?.average(),
    inBedNights = distinctNights(entries.filter { inBedMinutes(it) != null }),
    quality = entries.mapNotNull { it.quality?.toDouble() }.takeIf { it.isNotEmpty() }?.average(),
    latency = entries.mapNotNull { it.latency_min }.takeIf { it.isNotEmpty() }?.average(),
    awakenings = entries.mapNotNull { it.awakenings?.toDouble() }.takeIf { it.isNotEmpty() }?.average(),
    nocturia = entries.mapNotNull { it.nocturia?.toDouble() }.takeIf { it.isNotEmpty() }?.average(),
    nightsLogged = distinctNights(entries),
)

/** Independent evidence; any invalid or overlapping stage invalidates the total. */
fun deviceStageMinutes(entry: SleepEntryOut): Double? {
    val win = nightWindow(entry) ?: return null
    if (inBedMinutes(entry) == null) return null
    val stages = entry.stages?.takeIf { it.isNotEmpty() } ?: return null
    val intervals = stages.map { st ->
        val start = sleepInstant(st.start) ?: return null
        val end = sleepInstant(st.end) ?: return null
        Triple(start, end, st.stage)
    }.sortedBy { it.first }
    var previous = win.start
    var total = 0.0
    for ((start, end, stage) in intervals) {
        if (stage !in listOf("light","rem","deep","awake","out_of_bed") || start < previous ||
            start < win.start || end <= start || end > win.end) return null
        if (stage in listOf("light","rem","deep")) total += (end-start)/60000.0
        previous = end
    }
    return total.takeIf { it > 0 }
}

val SLEEP_METRICS = listOf(
    SleepMetric(
        "duration", "Asleep time", "h", ::eligibleAsleepMinutes,
        toChart = { Math.round(it / 60.0 * 100) / 100.0 }, axisLabel = "Asleep time (hours)",
    ),
    SleepMetric("in_bed", "Time in bed", "h", ::inBedMinutes,
        toChart = { Math.round(it / 60.0 * 100) / 100.0 }, axisLabel = "Time in bed (hours)"),
    SleepMetric("quality", "Quality", "/5", { it.quality?.toDouble() }, axisLabel = "Quality (1–5)"),
    SleepMetric(
        "awakenings", "Awakenings", "", { it.awakenings?.toDouble() },
        axisLabel = "Awakenings (count)",
    ),
    SleepMetric(
        "nocturia", "Times up to pee", "", { it.nocturia?.toDouble() },
        axisLabel = "Times up to pee (count)",
    ),
    SleepMetric("latency", "Time to fall asleep", "min", { it.latency_min }, axisLabel = "Time to fall asleep (minutes)"),
)

/** Average of a metric's non-null values over [entries], or null if none. */
fun avgSleepMetric(entries: List<SleepEntryOut>, metric: SleepMetric): Double? =
    entries.mapNotNull(metric.extract).takeIf { it.isNotEmpty() }?.average()

/** Minutes-since-midnight of the wall-clock time in an ISO timestamp, or null. */
/**
 * Minutes after midnight that an instant reads as in the user's ACCOUNT timezone, or null.
 *
 * Two fixes over the old one-liner, both of which quietly changed the schedule average:
 *  - it read the time AS WRITTEN in the string's own offset, so a night written by web (a UTC
 *    instant) rendered in UTC rather than the zone it was typed in;
 *  - an offset-LESS timestamp threw, returned null, and that night silently vanished from the
 *    average — it's now read as UTC, matching the server's own normalisation.
 * TWIN: web `clockMinutes` in `lib/sleep.ts`.
 */
private fun minutesOfDay(iso: String?): Int? {
    if (iso.isNullOrBlank()) return null
    val zoned = runCatching { java.time.OffsetDateTime.parse(iso).atZoneSameInstant(displayZone()) }
        .recoverCatching {
            java.time.LocalDateTime.parse(iso)
                .atOffset(java.time.ZoneOffset.UTC)
                .atZoneSameInstant(displayZone())
        }
        .getOrNull() ?: return null
    return zoned.hour * 60 + zoned.minute
}

/** "23:14" clock from minutes-after-midnight (wraps a day). Minutes are ROUNDED — truncating
 *  turned an average bedtime of 23:14.7 into 23:14. TWIN: web `fmtClock`. */
fun fmtClock(minutes: Double): String {
    val m = ((Math.round(minutes) % 1440) + 1440) % 1440
    return "%02d:%02d".format(m / 60, m % 60)
}

/** Average bedtime / wake time + a consistency label from bedtime spread. Clock times are
 *  minutes-after-midnight; the caller renders them with [fmtClock]. */
data class SleepSchedule(
    val bedtime: Double,
    val wake: Double,
    val consistency: String,
    val count: Int,
)

/** Fewer timed nights than this and the spread isn't a pattern worth naming. */
const val MIN_SCHEDULE_NIGHTS = 3

/**
 * Recorded bedtimes on the continuous late-night axis (12:00–36:00). Afternoon-or-later
 * bedtimes belong to the previous evening, so shifting them keeps a pre-/post-midnight
 * cluster from averaging out to noon.
 */
private fun shiftedBedtimes(entries: List<SleepEntryOut>): List<Double> =
    entries.mapNotNull { minutesOfDay(it.sleep_start) }
        .map { (if (it < 12 * 60) it + 24 * 60 else it).toDouble() }

private fun sdOf(xs: List<Double>, mean: Double): Double =
    kotlin.math.sqrt(xs.sumOf { (it - mean) * (it - mean) } / xs.size)

/** Average bedtime + wake clock-time and a consistency label, from the nights that have a
 *  recorded sleep_start/sleep_end. Null below [MIN_SCHEDULE_NIGHTS] timed nights — two
 *  nights is not a pattern. TWIN: web `sleepSchedule`. */
fun sleepSchedule(entries: List<SleepEntryOut>): SleepSchedule? {
    val beds = shiftedBedtimes(entries)
    val wakes = entries.mapNotNull { minutesOfDay(it.sleep_end) }.map { it.toDouble() }
    if (beds.size < MIN_SCHEDULE_NIGHTS) return null
    val meanBed = beds.average()
    val meanWake = if (wakes.isNotEmpty()) wakes.average() else meanBed
    val sd = sdOf(beds, meanBed)
    val consistency = when {
        sd <= 30 -> "Very consistent"
        sd <= 60 -> "Fairly consistent"
        else -> "Variable"
    }
    return SleepSchedule(bedtime = meanBed, wake = meanWake, consistency = consistency, count = beds.size)
}

/** Bedtime spread in minutes — the number behind the "Very consistent / Fairly consistent /
 *  Variable" label, which was computed and then thrown away. Null below the same minimum
 *  [sleepSchedule] uses. TWIN: web `bedtimeSdMinutes`. */
fun bedtimeSdMinutes(entries: List<SleepEntryOut>): Double? {
    val beds = shiftedBedtimes(entries)
    if (beds.size < MIN_SCHEDULE_NIGHTS) return null
    return sdOf(beds, beds.average())
}

/** The nightly duration sleep debt is measured against — 8h, the midpoint of the 7–9h adult
 *  band the verdict ladder already uses. One constant so every client reports the same debt.
 *  TWIN: web `SLEEP_TARGET_MIN`; web `sleepTargetMin(member)` (the person's own `sleep_target_min`
 *  when a whole number in 240..840, else this default) gets its Android twin in the onboarding task. */
const val SLEEP_TARGET_MIN = 480.0

/** The nightly sleep target for one person: their stored `sleep_target_min` when it is inside the
 *  allowed 240-840 minutes, else the 8-hour default (null, 0 and out-of-range all read as unset).
 *  TWIN: web `sleepTargetMin` in `sleep.ts`. */
fun sleepTargetMin(member: com.dossiermd.data.MemberDto?): Double =
    member?.sleep_target_min?.takeIf { it in 240..840 }?.toDouble() ?: SLEEP_TARGET_MIN

/** The overview's debt line: "2h 56m of sleep debt against an 8h night · 5 eligible asleep
 *  nights." Targets run 4h-14h ([sleepTargetMin]); of those only 8h and 11h are said with a vowel
 *  sound, so they take "an". */
fun sleepDebtLine(debtMin: Double, targetMin: Double, eligibleNights: Int): String {
    val target = fmtDuration(targetMin)
    val article = if (target.startsWith("8") || target.startsWith("11")) "an" else "a"
    return "${fmtDuration(debtMin)} of sleep debt against $article $target night · $eligibleNights eligible asleep nights."
}

/** Cumulative sleep debt in minutes over the given nights against a nightly target: the
 *  shortfalls, net of any surplus, floored at zero. Null when no night has a duration.
 *  TWIN: web `sleepDebt`. */
fun sleepDebt(entries: List<SleepEntryOut>, targetMin: Double): Double? {
    val durations = entries.mapNotNull(::eligibleAsleepMinutes)
    if (durations.isEmpty()) return null
    return maxOf(0.0, durations.sumOf { targetMin - it })
}

/** The sentence above the sleep overview card's figure: "Averaging {avg} — {delta}
 *  under/over your {target} target", or null below 3 distinct nights (then the card shows the
 *  plain "Sleep" title instead). Follows the card's own displayed average byte-for-byte —
 *  [avgSleepMetric] over every entry, including its per-entry weighting (a night logged twice
 *  counts twice) — because that average is a cross-platform twin (`web/src/lib/sleep.ts`, iOS
 *  `SleepScreen.swift`); this project is Android-only, so it cannot change that aggregation on
 *  one platform without the headline and the card disagreeing on screen. Per-night averaging is
 *  a cross-platform follow-up, not an Android-only fix (tracked as an issue).
 *
 *  Android-only: web/iOS have no counterpart yet. */
internal fun sleepHeadline(entries: List<SleepEntryOut>, targetMin: Double = SLEEP_TARGET_MIN): String? {
    if (distinctNights(entries) < 3) return null
    val summary = summarise(entries)
    if (summary.eligibleNights == 0) return "Time in bed — asleep time not recorded"
    if (summary.eligibleNights < 3) return null
    val avg = summary.duration ?: return null
    val diff = targetMin - avg
    val base = "Averaging ${fmtDuration(avg)}"
    return when {
        kotlin.math.abs(diff) < 10 -> "$base — on target"
        diff > 0 -> "$base — ${fmtDuration(diff)} under your ${fmtDuration(targetMin)} target"
        else -> "$base — ${fmtDuration(-diff)} over your ${fmtDuration(targetMin)} target"
    }
}

/** Fewest nights we'll call a personal sleep baseline from. Below this a "short night" would
 *  just be "shorter than the handful you happened to log". TWIN: web `MIN_BASELINE_NIGHTS`. */
const val MIN_BASELINE_NIGHTS = 14

/** The duration below which a night counts as short FOR THIS PERSON — their own 25th
 *  percentile, never a population cutoff. Linear-interpolated to match the server's
 *  `_percentile` in `app/services/triggers.py`, so the journal's on-device mood correlation
 *  and the server-side trigger finder dichotomise sleep identically. Null until [minNights]
 *  nights carry a duration. TWIN: web `shortNightThreshold` in `web/src/lib/sleep.ts`. */
fun shortNightThreshold(
    entries: List<SleepEntryOut>,
    minNights: Int = MIN_BASELINE_NIGHTS,
): Double? {
    val s = entries.mapNotNull(::eligibleAsleepMinutes).sorted()
    if (s.size < minNights) return null
    if (s.size == 1) return s[0]
    val rank = 0.25 * (s.size - 1)
    val lo = kotlin.math.floor(rank).toInt()
    val hi = kotlin.math.ceil(rank).toInt()
    return if (lo == hi) s[lo] else s[lo] + (rank - lo) * (s[hi] - s[lo])
}

/** Device-only efficiency; TWIN: web sleep.ts ↔ iOS SleepScreen.swift ↔ backend hubs/series.py. */
fun timedEfficiency(entry: SleepEntryOut): Double? {
    if (entry.duration_basis != "device") return null
    val asleep = eligibleAsleepMinutes(entry) ?: return null
    val inBed = inBedMinutes(entry) ?: return null
    return asleep / inBed * 100
}

/** "7h 30m" from minutes; em dash when null (the dash lives HERE, not bolted onto every call
 *  site). Minutes are ROUNDED and a whole hour drops the "0m". TWIN: web `fmtDuration`. */
fun fmtDuration(min: Double?): String {
    if (min == null) return "—"
    val total = Math.round(min).toInt()
    val h = total / 60
    val m = total % 60
    return if (m != 0) "${h}h ${m}m" else "${h}h"
}

/** TWIN: web sleepLegacyDurationText ↔ iOS Screens/SleepScreen.swift. */
fun sleepLegacyDurationText(minutes: Double?): String? =
    minutes?.let { "Earlier recorded total ${fmtDuration(it)}" }

/** A stored number without a pointless ".0" — latency/duration ride the wire as Doubles. */
private fun plainNum(v: Double): String =
    if (v % 1.0 == 0.0) v.toInt().toString() else "%.1f".format(v)

/** "N minutes above/below your 28-day average" for the night-detail hero — this night's
 *  duration against the person's own recent baseline, not a population figure. Null without a
 *  baseline (too few nights in the window) or when the two round to the same minute. */
private fun sleepAverageComparisonLine(durationMin: Double, avgMin: Double?): String? {
    if (avgMin == null) return null
    val diff = Math.round(durationMin - avgMin).toInt()
    if (diff == 0) return "Right at your 28-day average."
    val mins = kotlin.math.abs(diff)
    val direction = if (diff > 0) "above" else "below"
    return "$mins minute${if (mins == 1) "" else "s"} $direction your 28-day average."
}

// ---------------------------------------------------------------------------
// Holistic (sensor-based) sleep quality. Corroborates — never replaces — the self-reported
// quality/5 using wearable readings taken DURING the sleep window: overnight heart rate, SpO2,
// and (when present) the stage hypnogram. Scores only the sub-signals present. Wearable-gated:
// a manual/quick-logged night (no sleep_start/end) returns null.
// TWIN: web `web/src/lib/sleep.ts` (holisticSleepQuality + helpers) — keep byte-identical.

/** One overnight reading: epoch-ms instant + value. */
data class OvernightSample(val at: Long, val value: Double)

data class NightWindow(val start: Long, val end: Long)

data class HolisticSleepQuality(
    val score: Int,
    val band: String, // "restful" | "fair" | "restless"
    /** Share of the full sensor set that actually contributed (0–1): heart rate carries 0.5
     *  (dip + arousals), SpO2 0.3, stages 0.2. The score is a weighted mean over the signals
     *  PRESENT, so a stages-only night resolves to 100 × 0.2 / 0.2 = 100 — a perfect score
     *  from one saturated signal. Coverage is what stops that reading as the whole picture. */
    val coverage: Double,
    /** Fewer than two independent signals — the score is indicative, not a composite. */
    val partial: Boolean,
    val headline: String,
    val contributors: List<String>,
    val sensors: List<String>,
    val hrMin: Double?,
    val hrDipPct: Double?,
    val spo2Min: Double?,
    val spo2TimeBelow90Pct: Double?,
    val disturbances: Int?,
    val efficiencyPct: Double?,
    val concern: Boolean,
)

private fun clampD(v: Double, lo: Double, hi: Double): Double = maxOf(lo, minOf(hi, v))

/** The absolute [start,end] instant window of one night, or null for an untimed (manual) night. */
fun nightWindow(entry: SleepEntryOut): NightWindow? {
    val s = entry.sleep_start ?: return null
    val e = entry.sleep_end ?: return null
    val sm = sleepInstant(s) ?: return null
    val em = sleepInstant(e) ?: return null
    if (em <= sm) return null
    return NightWindow(sm, em)
}

/** Readings whose instant falls inside the night window, oldest-first. */
fun samplesInWindow(readings: List<MeasurementOut>, win: NightWindow): List<OvernightSample> =
    readings.mapNotNull { r ->
        val checked = measurementForComputation(r) ?: return@mapNotNull null
        val at = measuredMillis(r.measured_at)
        if (at in win.start..win.end) OvernightSample(at, checked.value) else null
    }.sortedBy { it.at }

/** Count arousal "runs" — contiguous stretches above a spike threshold (a dense cluster counts once). */
private fun countArousals(samples: List<OvernightSample>, threshold: Double): Int {
    var runs = 0
    var inRun = false
    for (s in samples) {
        if (s.value > threshold) {
            if (!inRun) runs++
            inRun = true
        } else {
            inRun = false
        }
    }
    return runs
}

/** Sleep efficiency % = asleep time (light+rem+deep) / time in bed. Null without stages. */
private fun stageEfficiency(entry: SleepEntryOut, win: NightWindow): Double? {
    if (entry.duration_basis != "device" || eligibleAsleepMinutes(entry) == null) return null
    val asleep = deviceStageMinutes(entry) ?: return null
    val inBed = inBedMinutes(entry) ?: return null
    return asleep / inBed * 100
}

/** Composite recovery/quality read for one night from its overnight sensors. TWIN: web. */
fun holisticSleepQuality(
    entry: SleepEntryOut,
    hr: List<OvernightSample>,
    spo2: List<OvernightSample>,
): HolisticSleepQuality? {
    val win = nightWindow(entry) ?: return null

    data class Part(val score: Double, val weight: Double)
    val parts = mutableListOf<Part>()
    val contributors = mutableListOf<String>()
    val sensors = mutableListOf<String>()
    var hrMin: Double? = null
    var hrDipPct: Double? = null
    var disturbances: Int? = null
    var spo2Min: Double? = null
    var spo2Below: Double? = null

    if (hr.size >= 10) {
        val vals = hr.map { it.value }
        val mean = vals.average()
        val sd = kotlin.math.sqrt(vals.sumOf { (it - mean) * (it - mean) } / vals.size)
        hrMin = vals.min()
        hrDipPct = if (mean > 0) (mean - hrMin!!) / mean * 100 else null
        parts.add(Part(clampD(((hrDipPct ?: 0.0) - 2) / 16 * 100, 0.0, 100.0), 0.3))
        disturbances = countArousals(hr, mean + 1.5 * sd)
        parts.add(Part(clampD(100.0 - disturbances!! * 12.0, 0.0, 100.0), 0.2))
        sensors.add("heart rate")
        hrDipPct?.let { contributors.add("HR dipped ${Math.round(it)}% overnight") }
        if (disturbances!! > 0) {
            contributors.add("$disturbances HR arousal${if (disturbances == 1) "" else "s"}")
        }
    }

    if (spo2.size >= 10) {
        val vals = spo2.map { it.value }
        spo2Min = vals.min()
        spo2Below = vals.count { it < 90 }.toDouble() / vals.size * 100
        parts.add(
            Part(clampD(100.0 - spo2Below!! * 2 - maxOf(0.0, 94 - spo2Min!!) * 8, 0.0, 100.0), 0.3),
        )
        sensors.add("SpO2")
        contributors.add("SpO₂ low of ${Math.round(spo2Min!!)}%")
    }

    val efficiency = stageEfficiency(entry, win)
    efficiency?.let {
        parts.add(Part(clampD((it - 60) / 35 * 100, 0.0, 100.0), 0.2))
        sensors.add("stages")
        contributors.add("${Math.round(it)}% sleep efficiency")
    }

    if (parts.isEmpty()) return null
    val totalWeight = parts.sumOf { it.weight }
    val score = Math.round(parts.sumOf { it.score * it.weight } / totalWeight).toInt()
    val band = if (score >= 75) "restful" else if (score >= 55) "fair" else "restless"
    // TOTAL_SENSOR_WEIGHT: HR dip 0.3 + HR arousals 0.2 + SpO2 0.3 + stages 0.2.
    val coverage = totalWeight / 1.0
    val partial = sensors.size < 2
    val headline = if (partial) {
        // One signal can't claim "strong recovery signals" — say what it actually saw.
        val lead = when (band) {
            "restful" -> "Looks restful"
            "fair" -> "Looks fair"
            else -> "Looks restless"
        }
        "$lead — based on ${sensors.joinToString(" · ")} only"
    } else {
        when (band) {
            "restful" -> "Restful — strong recovery signals"
            "fair" -> "Fairly restful"
            else -> "Restless — disturbed recovery signals"
        }
    }
    val concern = spo2Below != null && spo2Below!! >= 5
    return HolisticSleepQuality(
        score, band, coverage, partial, headline, contributors, sensors,
        hrMin, hrDipPct, spo2Min, spo2Below, disturbances, efficiency, concern,
    )
}

// ---------------------------------------------------------------------------
// Sleep screen cards
// ---------------------------------------------------------------------------

/**
 * Metric-switchable nightly trend over the page's window — pick the metric to plot
 * (Duration / Quality / Awakenings / Nocturia / Latency) and chart the chosen series.
 * The window comes from the page's single selector; the chart is DATE-scaled, so a
 * fortnight without a log leaves a fortnight-wide gap rather than one even step.
 */
@Composable
internal fun SleepTrendCard(window: List<SleepEntryOut>) {
    var metricKey by remember { mutableStateOf("duration") }
    val metric = if (metricKey == "duration") sleepDurationMetric(window) else SLEEP_METRICS.first { it.key == metricKey }

    SectionCard(title = "Trend") {
        ChipRow(
            options = SLEEP_METRICS.map { it.key to it.label },
            selected = metric.key,
            onSelect = { metricKey = it },
        )

        Spacer(Modifier.height(12.dp))

        // Oldest-first, one point per night that HAS this metric. TWIN: web sleepChartData.
        val points = window
            .sortedBy { it.night_of }
            .mapNotNull { e ->
                val day = runCatching { java.time.LocalDate.parse(e.night_of) }.getOrNull()
                val v = metric.extract(e)
                if (day == null || v == null) null else day to metric.toChart(v)
            }
        if (points.size < 2) {
            MutedText(
                if (points.isEmpty()) "No ${metric.label.lowercase()} data in this range."
                else "Add another night to see a trend.",
            )
            return@SectionCard
        }

        val values = points.map { it.second }
        val min = values.min()
        val max = values.max()
        val spread = max - min
        // TWIN: web SleepPage/SleepCard/GlanceTileBodies duration callback ↔ iOS SleepTrendCard.
        val ticks = (if (spread <= 0.0) listOf(min) else listOf(max, (min + max) / 2.0, min)).map { v ->
            v to if (metricKey == "duration") fmtDuration(Math.round(v * 60).toDouble()) else plainNum(v)
        }
        val unitSuffix = metric.unit.takeIf { it.isNotBlank() }?.let { " $it" } ?: ""
        val firstDay = points.first().first
        val lastDay = points.last().first
        val daySpan = (lastDay.toEpochDay() - firstDay.toEpochDay()).coerceAtLeast(1L)
        val lineColor = MaterialTheme.colorScheme.primary
        val axisColor = MaterialTheme.colorScheme.onSurfaceVariant
        val gridColor = axisColor.copy(alpha = 0.15f)
        val density = LocalDensity.current
        // Gutters: a left strip for the value ticks + rotated Y title, a bottom strip for the
        // date ticks + X title.
        val leftPadPx = with(density) { 46.dp.toPx() }
        val bottomPadPx = with(density) { 30.dp.toPx() }
        val topPadPx = with(density) { 4.dp.toPx() }
        val labelPx = with(density) { 10.sp.toPx() }
        // TalkBack can't see a Canvas — name the metric and the range it covers.
        val chartDesc = "${metric.label} per night, ${points.size} nights, " +
            "${plainNum(min)}–${plainNum(max)}$unitSuffix. Y axis: ${ticks.joinToString(", ") { it.second }}"
        androidx.compose.foundation.Canvas(
            modifier = Modifier
                .fillMaxWidth()
                .height(160.dp)
                .padding(vertical = 8.dp)
                .semantics { contentDescription = chartDesc },
        ) {
            val w = size.width
            val h = size.height
            val plotW = (w - leftPadPx).coerceAtLeast(1f)
            val plotH = (h - bottomPadPx - topPadPx).coerceAtLeast(1f)
            val plotBottom = topPadPx + plotH
            // Date-proportional x — index spacing hid gaps in logging entirely.
            fun px(d: java.time.LocalDate) =
                leftPadPx + ((d.toEpochDay() - firstDay.toEpochDay()).toFloat() / daySpan) * plotW
            // A perfectly consistent week has no spread; draw it mid-frame rather than pinned
            // to the bottom edge (which is where `(v - min) / 1.0` put it).
            fun py(v: Double) =
                if (spread <= 0.0) {
                    topPadPx + plotH / 2f
                } else {
                    topPadPx + (plotH - ((v - min) / spread).toFloat() * plotH)
                }

            val labelPaint = android.graphics.Paint().apply {
                color = axisColor.toArgb()
                textSize = labelPx
                isAntiAlias = true
            }
            val nc = drawContext.canvas.nativeCanvas
            // Y ticks: max / mid / min — a single mid tick when every night is identical.
            ticks.forEach { (v, s) ->
                val y = py(v)
                drawLine(
                    gridColor,
                    androidx.compose.ui.geometry.Offset(leftPadPx, y),
                    androidx.compose.ui.geometry.Offset(w, y),
                    strokeWidth = 1f,
                )
                nc.drawText(
                    s,
                    (leftPadPx - 4f - labelPaint.measureText(s)).coerceAtLeast(0f),
                    y + labelPx / 3f,
                    labelPaint,
                )
            }
            // X ticks: the first and last night, in the account's date format (never raw ISO).
            listOf(firstDay to false, lastDay to true).forEach { (d, atEnd) ->
                val s = fmtDate(d.toString()).ifBlank { d.toString() }
                val tw = labelPaint.measureText(s)
                val tx = (if (atEnd) px(d) - tw else px(d))
                    .coerceIn(leftPadPx, (w - tw).coerceAtLeast(leftPadPx))
                nc.drawText(s, tx, plotBottom + labelPx + 2f, labelPaint)
            }
            // Axis titles: X centred under the date ticks, Y rotated at the far left.
            val titlePaint = android.graphics.Paint().apply {
                color = axisColor.toArgb()
                textSize = labelPx
                isAntiAlias = true
                isFakeBoldText = true
            }
            nc.drawText("Date", leftPadPx + (plotW - titlePaint.measureText("Date")) / 2f, h - 2f, titlePaint)
            nc.save()
            val cy = topPadPx + plotH / 2f
            nc.rotate(-90f, labelPx, cy)
            nc.drawText(metric.axisLabel, labelPx - titlePaint.measureText(metric.axisLabel) / 2f, cy, titlePaint)
            nc.restore()

            val path = androidx.compose.ui.graphics.Path()
            points.forEachIndexed { i, (d, v) ->
                val x = px(d)
                val y = py(v)
                if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
            }
            drawPath(path, color = lineColor, style = androidx.compose.ui.graphics.drawscope.Stroke(width = 3f))
            points.forEach { (d, v) ->
                drawCircle(lineColor, radius = 4f, center = androidx.compose.ui.geometry.Offset(px(d), py(v)))
            }
        }
        MutedText(
            "${plainNum(min)}–${plainNum(max)}$unitSuffix · avg ${plainNum(values.average())}$unitSuffix",
        )
    }
}

/** Average bedtime + wake time + a consistency label from the bedtime stddev, over the
 *  page's window (it used to hardcode 30 days regardless of what the selector said). */
@Composable
private fun SleepScheduleCard(window: List<SleepEntryOut>) {
    val schedule = sleepSchedule(window) ?: return
    SectionCard(title = "Sleep schedule") {
        MutedText("Average bedtime: ${fmtTime(fmtClock(schedule.bedtime))}")
        MutedText("Average wake time: ${fmtTime(fmtClock(schedule.wake))}")
        MutedText(
            "Consistency: ${schedule.consistency} (over ${schedule.count} timed " +
                "night${if (schedule.count == 1) "" else "s"})",
        )
    }
}

/**
 * Sensor-based sleep quality — a composite recovery read from the wearable readings taken DURING
 * the night (overnight HR, SpO2, sleep stages), corroborating the self-reported quality/5. Purely
 * wellness framing — never a diagnosis. Compute lives in holisticSleepQuality (twin of
 * web/src/lib/sleep.ts). TWIN: web `HolisticSleepCard` in pages/SleepPage.tsx.
 */
@Composable
private fun HolisticSleepCard(q: HolisticSleepQuality, nightOf: String) {
    val tone = when (q.band) {
        "restful" -> MaterialTheme.colorScheme.primary
        "fair" -> MaterialTheme.colorScheme.tertiary
        else -> MaterialTheme.colorScheme.error
    }
    SectionCard(title = "Sensor sleep quality · ${fmtDate(nightOf).ifBlank { nightOf }}") {
        Row(
            Modifier.fillMaxWidth().background(tone.copy(alpha = 0.12f), RoundedCornerShape(12.dp)).padding(10.dp),
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                "${q.score}",
                style = MaterialTheme.typography.headlineSmall,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface,
            )
            Text("/100", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.weight(1f))
            Text(q.headline, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
        }
        if (q.contributors.isNotEmpty()) {
            MutedText(q.contributors.joinToString(" · "))
        }
        MutedText(
            "From ${q.sensors.joinToString(" · ")} during the night. A wellness estimate, not a diagnosis.",
        )
        if (q.concern) {
            Text(
                "Blood-oxygen dipped below 90% for part of the night — worth mentioning to your doctor.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
            )
        }
    }
}

/** Newest-first journal, paginated 20 at a time with a Load more affordance. Tapping a row
 *  opens THAT night's detail (the chevron the row draws); edit and delete live inside it and
 *  in the row's overflow. */
@Composable
private fun NightlyJournalCard(
    sorted: List<SleepEntryOut>,
    selectionEnabled: Boolean,
    selectedId: String?,
    onOpen: (SleepEntryOut) -> Unit,
    onEdit: ((SleepEntryOut) -> Unit)?,
    onDelete: ((SleepEntryOut) -> Unit)?,
) {
    var shown by remember(sorted.size) { mutableStateOf(20) }
    SectionCard(title = "Nightly journal") {
        if (sorted.isEmpty()) {
            MutedText("No sleep entries yet.")
        } else {
            sorted.take(shown).forEach { entry ->
                SleepJournalRow(
                    entry = entry,
                    selected = if (selectionEnabled) selectedId == entry.id else null,
                    onOpen = { onOpen(entry) },
                    onEdit = onEdit?.let { edit -> { edit(entry) } },
                    onDelete = onDelete?.let { delete -> { delete(entry) } },
                )
            }
            if (shown < sorted.size) {
                OutlinedButton(
                    onClick = { shown += 20 },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Load more") }
            }
        }
    }
}

/** One journal row. A nullable [selected] keeps compact navigation source-compatible while
 * wide mode exposes selected semantics and highlighting. */
@Composable
private fun SleepJournalRow(
    entry: SleepEntryOut,
    selected: Boolean?,
    onOpen: () -> Unit,
    onEdit: (() -> Unit)?,
    onDelete: (() -> Unit)?,
) {
    val trailing: (@Composable () -> Unit)? =
        if (!entry.id.startsWith("pending:") && (onEdit != null || onDelete != null)) {
            {
                SleepRowMenu(
                    onEdit = { onEdit?.invoke() },
                    onDelete = { onDelete?.invoke() },
                )
            }
        } else {
            null
        }
    val row: @Composable () -> Unit = {
        RowItem(
            title = fmtDate(entry.night_of).ifBlank { entry.night_of },
            subtitle = sleepSubtitle(entry) + if (entry.id.startsWith("pending:")) " · Pending sync" else "",
            onClick = if (selected == null) onOpen else null,
            trailing = trailing,
        )
    }
    if (selected == null) {
        row()
        return
    }
    Box(
        Modifier
            .fillMaxWidth()
            .clip(CardShape)
            .background(
                if (selected) MaterialTheme.colorScheme.secondaryContainer
                else MaterialTheme.colorScheme.surface,
            )
            .semantics(mergeDescendants = true) { this.selected = selected }
            .clickable(onClick = onOpen),
    ) {
        row()
    }
}

/** Row overflow for one logged night. Delete lives here rather than on the row tap, so a
 * tap on a journal row is never destructive. */
@Composable
private fun SleepRowMenu(onEdit: () -> Unit, onDelete: () -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        IconButton(onClick = { open = true }) {
            Icon(Icons.Outlined.MoreVert, contentDescription = "More options for this night")
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            DropdownMenuItem(text = { Text("Edit night") }, onClick = { open = false; onEdit() })
            DropdownMenuItem(text = { Text("Delete night") }, onClick = { open = false; onDelete() })
        }
    }
}

/** The clock time of one night's stored stamp, in the account's 12/24h format — read in the
 *  offset it was written in, so it reads back as the time that was typed. */
private fun nightClock(isoStamp: String?): String? = runCatching {
    fmtTime(java.time.OffsetDateTime.parse(isoStamp).toLocalTime())
}.getOrNull()

/**
 * One night, opened: its duration and quality, the bedtime and wake times IT recorded (not the
 * window average the schedule card shows), the counts worth mentioning, its efficiency, its
 * hypnogram and its notes — with edit and delete as actions inside it.
 * TWIN design: the archive viewer's `NightDetail` (`viewer/src/sections/Sleep.tsx`).
 */
@Composable
private fun SleepNightDestination(
    entry: SleepEntryOut,
    /** The person's own 28-day average duration (minutes), for the hero's comparison line. */
    avgDurationMin28d: Double?,
    /** The person's nightly sleep target in minutes ([sleepTargetMin]). */
    targetMin: Double,
    /** This night's own overnight resting heart rate (bpm) — null when this isn't the
     *  currently-scored wearable night, or the read hasn't landed 10+ samples. */
    restingHr: Double?,
    /** This night's own average overnight respiratory rate (breaths/min) — null when no
     *  respiratory_rate metric was recorded for the window. */
    breathsPerMin: Double?,
    sensorNote: String?,
    onEdit: (() -> Unit)?,
    onDelete: (() -> Unit)?,
    onDismiss: (() -> Unit)?,
) {
    val bed = nightClock(entry.sleep_start)
    val wake = nightClock(entry.sleep_end)
    val timing = when {
        bed != null && wake != null -> "In bed $bed–$wake"
        bed != null -> "Bedtime $bed"
        wake != null -> "Wake $wake"
        else -> "Logged as a duration, with no bedtime or wake time."
    }
    if (onDismiss != null) BackHandler(onBack = onDismiss)
    ScreenColumn(
        title = fmtDate(entry.night_of).ifBlank { entry.night_of },
        eyebrow = "Track · Sleep",
        intro = listOfNotNull(
            timing,
            sleepSourceLabel(entry.source, entry.source_app),
        ).joinToString(" · "),
        onBack = onDismiss,
        below = {},
        trailing = {},
    ) {
        sensorNote?.let { MutedText(it) }
        SectionCard {
            Text(sleepDurationText(entry), style = MaterialTheme.typography.headlineLarge)
            if (sleepDurationLabel(entry) == null) MutedText("Time asleep isn't known from bed and wake times alone.")
            if (timedEfficiency(entry) == null) MutedText("Sleep efficiency unavailable — awake time wasn't measured.")
            if (entry.duration_min != null && inBedMinutes(entry)?.let { entry.duration_min > it } == true && sleepDurationLabel(entry) != null)
                MutedText("Recorded asleep time exceeds time in bed — excluded from calculations.")
            val legacy = entry.legacy_duration_min ?: entry.duration_min?.takeIf { sleepDurationLabel(entry) == null }
            sleepLegacyDurationText(legacy)?.let { MutedText(it) }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                eligibleAsleepMinutes(entry)?.let { dur ->
                    if (dur >= targetMin) {
                        StatusTag("On target", Tone.SAGE)
                    } else {
                        StatusTag("Below target", Tone.OCHRE)
                    }
                }
                entry.quality?.let { StatusTag("Quality $it/5", Tone.MUTED) }
            }
            eligibleAsleepMinutes(entry)?.let { dur ->
                sleepAverageComparisonLine(dur, avgDurationMin28d)?.let { MutedText(it) }
            }
            entry.latency_min?.let { MutedText("${plainNum(it)} min to fall asleep") }
        }
        entry.stages?.takeIf { it.isNotEmpty() }?.let { stages ->
            SectionCard("Stages") { Hypnogram(stages) }
        }
        SectionCard("Overnight") {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                if (restingHr != null) {
                    // Frame 88's row (wake-ups / resting heart rate / breaths per minute) — only
                    // once this night's own overnight sensors actually scored it;
                    // otherwise the three tiles below stay exactly what they were, since a
                    // manual/quick-logged night, or one an older device didn't score, has no
                    // sensor reading to show instead.
                    StatTile("Wake-ups", entry.awakenings?.toString() ?: "0", Modifier.weight(1f))
                    StatTile("Resting heart rate", "${Math.round(restingHr)} bpm", Modifier.weight(1f))
                    StatTile("Breaths per minute", breathsPerMin?.let { plainNum(it) } ?: "—", Modifier.weight(1f))
                } else {
                    StatTile("Awakenings", entry.awakenings?.toString() ?: "—", Modifier.weight(1f))
                    StatTile("Sleep efficiency", timedEfficiency(entry)?.let { "${plainNum(Math.round(it * 10) / 10.0)}%" } ?: "—", Modifier.weight(1f))
                    StatTile("Times up to pee", entry.nocturia?.toString() ?: "—", Modifier.weight(1f))
                }
            }
        }
        entry.journal?.takeIf { it.isNotBlank() }?.let { note ->
            SectionCard("Journal") { Text(note, style = MaterialTheme.typography.bodyMedium) }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            onEdit?.let { edit -> Button(onClick = edit) { Text("Edit night") } }
            onDelete?.let { del -> TextButton(onClick = del) { Text("Delete night") } }
        }
    }
}

/** A night's provenance label: none for a typed-in night (whatever its source_app), else the
 *  ONE observation-source vocabulary (ui/Metrics.kt) with the provider — "Device · Oura".
 *  TWIN: web lib/sleep.ts `sleepSourceLabel` ↔ iOS Screens/SleepScreen.swift. */
internal fun sleepSourceLabel(source: String, sourceApp: String?): String? =
    if (source == "manual") null else sourceLabel(source, null, sourceApp)

private fun sleepSubtitle(entry: SleepEntryOut): String {
    val parts = mutableListOf<String>()
    parts.add(sleepDurationText(entry))
    entry.quality?.let { parts.add("Quality $it/5") }
    entry.latency_min?.let { parts.add("${plainNum(it)} min to sleep") }
    // A zero is the absence of a symptom, not a fact worth a chip.
    entry.awakenings?.takeIf { it > 0 }?.let { parts.add("$it awakening${if (it == 1) "" else "s"}") }
    entry.nocturia?.takeIf { it > 0 }?.let { parts.add("Up $it× in the night") }
    sleepSourceLabel(entry.source, entry.source_app)?.let { parts.add(it) }
    entry.journal?.takeIf { it.isNotBlank() }?.let { parts.add(it) }
    return parts.joinToString(" · ")
}

/**
 * Summary stat tiles over the page's window: avg duration, avg quality, avg latency, avg
 * awakenings, avg nocturia, and nights-logged. Blanks gracefully where a metric has no data.
 * The averages all come from the shared compute helpers.
 */
@Composable
private fun SleepSummaryCard(window: List<SleepEntryOut>) {
    SectionCard(title = "Summary") { SleepSummaryTiles(window) }
}

/** The summary tiles without their card — the hub sleep tile frames them itself. */
@Composable
internal fun SleepSummaryTiles(window: List<SleepEntryOut>) {
    val summary = summarise(window)
    val avgDuration = if (summary.eligibleNights > 0) summary.duration else summary.inBedDuration
    val avgQuality = avgSleepMetric(window, SLEEP_METRICS.first { it.key == "quality" })
    val avgLatency = avgSleepMetric(window, SLEEP_METRICS.first { it.key == "latency" })
    val avgAwakenings = avgSleepMetric(window, SLEEP_METRICS.first { it.key == "awakenings" })
    val avgNocturia = avgSleepMetric(window, SLEEP_METRICS.first { it.key == "nocturia" })

    // Two-column grid of stat tiles.
    val tiles = listOf(
        (if (summary.eligibleNights > 0) "Avg asleep time" else "Time in bed — asleep time not recorded") to fmtDuration(avgDuration),
        "Avg quality" to (avgQuality?.let { "%.1f/5".format(it) } ?: "—"),
        "Time to fall asleep" to (avgLatency?.let { "%.0f min".format(it) } ?: "—"),
        "Avg awakenings" to (avgAwakenings?.let { "%.1f".format(it) } ?: "—"),
        "Avg times up to pee" to (avgNocturia?.let { "%.1f".format(it) } ?: "—"),
        // Distinct nights, not rows — a night logged twice must not read as two.
        "Nights logged" to "${distinctNights(window)}",
    )
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        MutedText("${summary.eligibleNights} eligible asleep nights · ${summary.inBedNights} timed nights")
        tiles.chunked(2).forEach { rowTiles ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                rowTiles.forEach { (label, value) ->
                    StatTile(label, value, Modifier.weight(1f))
                }
                if (rowTiles.size == 1) Spacer(Modifier.weight(1f))
            }
        }
    }
}

/** The selected metric leads the page; detailed analytics remain one tap away. */
@Composable
private fun SleepOverviewCard(
    window: List<SleepEntryOut>,
    range: TimeRangeSel,
    onRangeChange: (TimeRangeSel) -> Unit,
    headline: String?,
    targetMin: Double,
) {
    var metricKey by remember { mutableStateOf("duration") }
    var expanded by remember { mutableStateOf(false) }
    val metric = if (metricKey == "duration") sleepDurationMetric(window) else SLEEP_METRICS.first { it.key == metricKey }
    val summary = summarise(window)
    val average = avgSleepMetric(window, metric)
    SectionCard {
        // Font-scale reflow: at 2x text the headline sentence and the range pill can't share a
        // row (`ChartTitleRow` in ui/TimeRange.kt owns the stacking rule; shared with the
        // Measurements/Nutrition-trends/Exercise-volume chart cards).
        ChartTitleRow(range, onRangeChange = onRangeChange) {
            Text(
                when (metric.key) {
                    "duration" -> headline ?: "Sleep"
                    "in_bed" -> if (summary.eligibleNights == 0) "Time in bed — asleep time not recorded" else "Time in bed"
                    else -> metric.label
                },
                // Serif, as the screen titles are: the headline is a sentence about the chart,
                // set as one rather than as a label.
                style = MaterialTheme.typography.titleMedium.copy(
                    fontFamily = MaterialTheme.typography.headlineMedium.fontFamily,
                    fontWeight = FontWeight.Normal,
                ),
            )
        }
        ChipRow(
            SLEEP_METRICS.map { metric ->
                metric.key to when (metric.key) {
                    // This card reports averages; distinguish its controls from the selected
                    // night's same-named facts when both panes are visible.
                    "awakenings" -> "Avg awakenings"
                    "nocturia" -> "Avg times up to pee"
                    else -> metric.label
                }
            },
            metric.key,
            { metricKey = it },
        )
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(14.dp),
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(
                    if (metric.key == "duration" || metric.key == "in_bed") fmtDuration(average)
                    else average?.let { "%.1f%s".format(it, metric.unit) } ?: "—",
                    style = MaterialTheme.typography.headlineMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                MutedText("${metric.label} · average of ${distinctNights(window.filter { metric.extract(it) != null })} of ${summary.nightsLogged} nights logged")
            }
            val points = window.sortedBy { it.night_of }.mapNotNull { e ->
                val date = runCatching { java.time.LocalDate.parse(e.night_of).toEpochDay() }.getOrNull()
                val value = metric.extract(e)
                if (date != null && value != null) date to value else null
            }
            if (points.size > 1) {
                val line = toneColor(Tone.OCHRE)
                Canvas(Modifier.weight(0.7f).height(40.dp).semantics {
                    contentDescription = "${metric.label} trend across ${points.size} nights; open detailed trends for dates and values"
                }) {
                    val low = points.minOf { it.second }
                    val spread = (points.maxOf { it.second } - low).coerceAtLeast(1.0)
                    val start = points.first().first
                    val days = (points.last().first - start).coerceAtLeast(1)
                    fun point(p: Pair<Long, Double>) = Offset(
                        (p.first - start).toFloat() / days * size.width,
                        size.height - ((p.second - low) / spread * (size.height - 4.dp.toPx())).toFloat() - 2.dp.toPx(),
                    )
                    points.zipWithNext().forEach { (a, b) -> drawLine(line, point(a), point(b), 2.dp.toPx()) }
                }
            }
        }
        if (metricKey == "duration") sleepDebt(window, targetMin)?.let { debt ->
            Text(sleepDebtLine(debt, targetMin, summarise(window).eligibleNights),
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.fillMaxWidth().background(toneTint(Tone.OCHRE), RoundedCornerShape(10.dp)).padding(10.dp))
        }
        TextButton(onClick = { expanded = !expanded }) {
            Text(if (expanded) "Hide detailed trends" else "Detailed trends")
        }
    }
    if (expanded) {
        SleepTrendCard(window)
        SleepSummaryCard(window)
    }
}

/** A single labelled summary statistic, reused across the sleep summary tiles. */
@Composable
private fun StatTile(label: String, value: String, modifier: Modifier = Modifier) {
    Column(modifier.padding(vertical = 4.dp)) {
        Text(value, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
        MutedText(label)
    }
}

/**
 * Compact last-14-nights summary of one member's sleep, plus their most recent
 * nights — the person-screen Sleep section. Reuses the shared sleep compute so
 * its numbers match the Sleep screen. [onOpenSleep] navigates to the full screen.
 */
@Composable
fun PersonSleepCard(entries: List<SleepEntryOut>, onOpenSleep: () -> Unit) {
    SectionCard("Sleep") {
        val sorted = entries.sortedByDescending { it.night_of }
        val window = sleepWindow(sorted, 14L)
        if (window.isEmpty()) {
            MutedText("No sleep logged in the last 14 nights.")
        } else {
            val summary=summarise(window)
            val avgDuration=if (summary.eligibleNights > 0) summary.duration else summary.inBedDuration
            val avgQuality = avgSleepMetric(window, SLEEP_METRICS.first { it.key == "quality" })
            MutedText("Last 14 nights · ${summary.eligibleNights} eligible asleep nights · ${summary.inBedNights} timed nights")
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                StatTile(if (summary.eligibleNights > 0) "Avg asleep time" else "Time in bed — asleep time not recorded", fmtDuration(avgDuration), Modifier.weight(1f))
                StatTile("Avg quality", avgQuality?.let { "%.1f/5".format(it) } ?: "—", Modifier.weight(1f))
                StatTile("Nights", distinctNights(window).toString(), Modifier.weight(1f))
            }
            sorted.take(3).forEach { entry ->
                RowItem(
                    title = fmtDate(entry.night_of).ifBlank { entry.night_of },
                    subtitle = sleepSubtitle(entry),
                )
            }
        }
        OutlinedButton(onClick = onOpenSleep, modifier = Modifier.fillMaxWidth()) {
            Text("Open Sleep")
        }
    }
}

// ---------------------------------------------------------------------------
// "Remind me to log sleep" — a recurring calendar event (event_type "sleep")
// that nudges the user nightly (or on chosen weekdays, for shift workers) to log
// their sleep. We keep it to a SINGLE reminder time + a day selection; full
// rotating-shift scheduling (multiple times, rotating patterns) is out of scope —
// weekday selection / a single time approximate it.
// ---------------------------------------------------------------------------

/** Weekday chips for the reminder, server convention Mon=0..Sun=6. */
private val SLEEP_WEEKDAYS = listOf(
    0 to "Mon", 1 to "Tue", 2 to "Wed", 3 to "Thu", 4 to "Fri", 5 to "Sat", 6 to "Sun",
)

/** The next date (today onward) whose weekday is in [weekdays] (Mon=0..Sun=6);
 *  today when [weekdays] is empty (every-day schedule). */
private fun nextMatchingDate(weekdays: Set<Int>): String {
    val today = todayDate()
    if (weekdays.isEmpty()) return today.toString()
    // DayOfWeek.value is Mon=1..Sun=7 → shift to Mon=0..Sun=6.
    var d = today
    repeat(7) {
        if (((d.dayOfWeek.value - 1)) in weekdays) return d.toString()
        d = d.plusDays(1)
    }
    return today.toString()
}

/** Human-readable schedule line for an existing sleep reminder. */
private fun sleepReminderLine(e: EventOut): String {
    val time = eventTimeLabel(e)
    val days = e.recurrence_weekdays
        ?.split(",")
        ?.mapNotNull { it.trim().toIntOrNull() }
        ?.sorted()
        ?.mapNotNull { idx -> SLEEP_WEEKDAYS.firstOrNull { it.first == idx }?.second }
        ?.takeIf { it.isNotEmpty() }
    return (if (days == null) "Every day" else days.joinToString(", ")) + (time?.let { " at $it" } ?: "")
}

private sealed interface SleepReminderAction {
    data class Create(val body: EventCreate) : SleepReminderAction
    data class Clear(val event: EventOut) : SleepReminderAction
}

@Composable
private fun SleepReminderCard(
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String,
    onCreated: () -> Unit,
    existing: List<EventOut>,
    /** Creates the reminder under the card's Idempotency-Key. */
    onCreate: suspend (WriteSnapshot) -> EventOut,
    onClear: suspend (EventOut) -> Unit,
    onTurnOn: suspend (EventOut) -> Unit,
    memberId: String,
    open: Boolean = true,
) {
    // 22:00 on every platform — a nudge to log the night belongs at bedtime, and web
    // already defaulted there. Twin: web SleepReminderCard.
    var time by remember { mutableStateOf("22:00") }
    // false = every day; true = only the selected weekdays.
    var specificDays by remember { mutableStateOf(false) }
    var selectedDays by remember { mutableStateOf<Set<Int>>(emptySet()) }
    var pendingAction by remember { mutableStateOf<SleepReminderAction?>(null) }
    val write = rememberCreateFormWrite(repo, familyId, listOf("sleep-reminder", memberId))
    // A lost answer locks schedule edits; Retry replays the frozen create and its key. The card outlives a
    // landed create, so that takes a fresh key for the next reminder — and so does a landed
    // Clear: it may have removed the very reminder a lost create filed under this key, and a
    // replay of a deleted reminder's receipt answers 404 for good.

    // A refusal the person can correct unlocks the schedule: "Set reminder" then sends what it shows.
    val pendingCreate = (pendingAction as? SleepReminderAction.Create)?.takeIf { write.editsLocked }
    val locked = pendingCreate != null || pendingAction is SleepReminderAction.Clear

    fun perform(action: SleepReminderAction) {
        val captured = pendingAction?.takeIf { locked } ?: action.also { pendingAction = it }
        if (captured is SleepReminderAction.Create) {
            write.runKeyed(repo, familyId, memberId, "events", captured.body,
                write = onCreate, onSuccess = {
                    specificDays = false; selectedDays = emptySet(); pendingAction = null; onCreated()
                })
        } else if (captured is SleepReminderAction.Clear) {
            write.run("Could not clear the sleep reminder. Try again.",
                write = { onClear(captured.event) }, onSuccess = { pendingAction = null })
        }
    }

    if (open) SectionCard(title = "Remind me to log sleep") {
        existing.forEach { e ->
            val action = SleepReminderAction.Clear(e)
            val thisPending = pendingAction == action
            Row(
                Modifier.fillMaxWidth().padding(vertical = 6.dp),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text(e.title.ifBlank { "Log your sleep" }, style = MaterialTheme.typography.bodyLarge)
                    MutedText(sleepReminderLine(e) + if (e.remind) "" else " · Off")
                }
                TurnOnReminder(e, enabled = !locked && !write.busy) {
                    write.run("Could not turn on the sleep reminder. Try again.", write = { onTurnOn(e) }, onSuccess = {})
                }
                TextButton(
                    enabled = (!locked || thisPending) && !write.busy,
                    onClick = { perform(action) },
                ) {
                    Text(
                        when {
                            thisPending && write.busy -> "Clearing…"
                            thisPending -> "Retry clear"
                            else -> "Clear reminder"
                        },
                    )
                }
            }
        }
        if (existing.isNotEmpty()) Spacer(Modifier.height(8.dp))

        MutedText("A daily nudge to record how you slept.")
        Spacer(Modifier.height(8.dp))
        TimeField("Reminder time", time, enabled = !locked) { time = it }
        Spacer(Modifier.height(8.dp))

        ChipRow(
            options = listOf("daily" to "Every day", "weekdays" to "Specific days"),
            selected = if (specificDays) "weekdays" else "daily",
            enabled = !locked,
            onSelect = { specificDays = it == "weekdays" },
        )
        if (specificDays) {
            Spacer(Modifier.height(8.dp))
            // Multi-select weekday chips (for shift work).
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                SLEEP_WEEKDAYS.forEach { (idx, label) ->
                    FilterChip(
                        selected = idx in selectedDays,
                        enabled = !locked,
                        onClick = {
                            selectedDays = if (idx in selectedDays) selectedDays - idx else selectedDays + idx
                        },
                        label = { Text(label) },
                    )
                }
            }
        }

        FormActionMessage(write.error, onRetry = if (write.canRetry) ({ write.retry() }) else null, failureRevision = write.failureRevision, onStartNewAfterReview = if (write.phase == WritePhase.PARKED) ({ write.startNewAfterReview(); pendingAction = null }) else null)
        Spacer(Modifier.height(12.dp))
        val canCreate = time.isNotBlank() && (!specificDays || selectedDays.isNotEmpty())
        Button(
            onClick = {
                if (pendingCreate != null) {
                    perform(pendingCreate)
                } else {
                    val days = if (specificDays) selectedDays else emptySet()
                    perform(
                        SleepReminderAction.Create(
                            EventCreate(
                                member_id = memberId,
                                event_type = "sleep",
                                scheduled_for = nextMatchingDate(days),
                                scheduled_time = time.trim(),
                                timezone = eventTimezone(time),
                                title = "Log your sleep",
                                recurrence_interval = 1,
                                // Every day → daily recurrence; specific days → weekly + CSV weekdays.
                                recurrence_unit = if (specificDays) "week" else "day",
                                recurrence_weekdays = if (specificDays) {
                                    days.sorted().joinToString(",")
                                } else {
                                    null
                                },
                                reminder_days_before = 0,
                            ),
                        ),
                    )
                }
            },
            modifier = Modifier.fillMaxWidth(),
            enabled = !write.editsLocked && !OfflineState.offline && !locked && canCreate,
        ) {
            Text(
                when {
                    pendingCreate != null && write.busy -> "Saving…"
                    pendingCreate != null -> "Retry reminder"
                    else -> "Set reminder"
                },
            )
        }
        pendingAction?.takeIf { locked }?.let { pending ->
            TextButton(
                enabled = !write.editsLocked,
                onClick = { if (!write.editsLocked) { pendingAction = null; write.clear() } },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(if (pending is SleepReminderAction.Create) "Edit schedule" else "Cancel retry")
            }
        }
    }
}

// TWIN: iOS sleepClockZone/sleepClockIso; web AddSleepDialog uses the account zone.
// An old night still carries its endpoint offset when no account zone is available.
private fun sleepClockZone(stored: String?): java.time.ZoneId =
    DateFormatPrefs.timeZone?.let { runCatching { java.time.ZoneId.of(it) }.getOrNull() }
        ?: runCatching { java.time.OffsetDateTime.parse(stored).offset }.getOrNull()
        ?: displayZone()

internal fun sleepClockIso(date: String, time: String, stored: String?): String =
    java.time.LocalDateTime.of(java.time.LocalDate.parse(date), java.time.LocalTime.parse(time))
        .atZone(sleepClockZone(stored))
        .format(java.time.format.DateTimeFormatter.ISO_OFFSET_DATE_TIME)

/** The clock time ("HH:mm") of a stored ISO instant in the account zone (else its stored offset),
 *  the inverse of [sleepClockIso], so a night round-trips as the times that were typed. This is the
 *  STORAGE value [TimeField] parses and re-displays via `fmtTime` — never the account's 12/24h
 *  display format itself, which would break that round trip. Same idiom as `nowClock()`
 *  (`DateFormat.kt`), rather than a raw `DateTimeFormatter.ofPattern` in this screen. */
private fun clockOf(isoStamp: String?): String? = runCatching {
    java.time.OffsetDateTime.parse(isoStamp).atZoneSameInstant(sleepClockZone(isoStamp)).toLocalTime()
        .let { "%02d:%02d".format(it.hour, it.minute) }
}.getOrNull()

/**
 * Log a night, or — when [existing] is non-null — edit that night in place (PATCH), which is
 * what the night-detail sheet's "Edit night" opens. Editing rather than delete-and-recreate
 * keeps the night's encrypted journal text and its id.
 *
 * Two ways to say how you slept, picked by the mode chips: bed & wake clock times, or just a
 * total. Twin: web `AddSleepDialog`.
 */
/** TWIN: iOS sleepEditPatch / web AddSleepDialog — untouched values stay on the server. */
internal fun sleepEditPatch(draft: SleepEntryUpdate, changed: Set<String>): com.google.gson.JsonObject =
    draft.toBody(clear = changed).apply {
        keySet().toList().filter { it !in changed }.forEach { remove(it) }
    }

@Composable
internal fun SleepEntryDialog(
    memberId: String,
    memberName: String,
    existing: SleepEntryOut?,
    error: String?,
    busy: Boolean,
    onDismiss: () -> Unit,
    onCreate: (SleepEntryCreate) -> Unit,
    onUpdate: (String, com.google.gson.JsonObject) -> Unit,
    createWrite: FormWriteState? = null,
    memory: CreateFormMemory? = null,
    members: List<MemberDto> = emptyList(),
    onMemberChange: (String) -> Unit = {},
) {
    var nightOf by rememberField(memory, "nightOf", existing) { existing?.night_of ?: today() }
    var bedtime by rememberField(memory, "bedtime", existing) { clockOf(existing?.sleep_start) ?: "23:00" }
    var wakeTime by rememberField(memory, "wakeTime", existing) { clockOf(existing?.sleep_end) ?: "07:00" }
    // "I slept about seven hours." The API has always taken a bare duration_min, and no client
    // could send one — so an untimed night meant inventing clock times nobody remembers, which
    // then corrupted the schedule and consistency stats. A night already stored without a
    // bedtime opens in duration mode. Twin: web `AddSleepDialog`'s Mode.
    var changed by remember(existing?.id) { mutableStateOf(emptySet<String>()) }
    var modeChanged by remember(existing?.id) { mutableStateOf(false) }
    var mode by rememberField(memory, "mode", existing) { if (existing != null && existing.sleep_start == null) "duration" else "times" }
    val roundedDuration = existing?.duration_min?.let { Math.round(it).toDouble() }
    var durHours by rememberField(memory, "durHours", existing) { roundedDuration?.let { formatDecimalInput(kotlin.math.floor(it / 60)) } ?: "7" }
    var durMins by rememberField(memory, "durMins", existing) { roundedDuration?.let { formatDecimalInput(it % 60) } ?: "30" }
    var quality by rememberField(memory, "quality", existing) { existing?.quality }
    var latency by rememberField(memory, "latency", existing) { existing?.latency_min?.let { formatDecimalInput(it) } ?: "" }
    var awakenings by rememberField(memory, "awakenings", existing) { existing?.awakenings?.toString() ?: "0" }
    var nocturia by rememberField(memory, "nocturia", existing) { existing?.nocturia?.toString() ?: "0" }
    var journal by rememberField(memory, "journal", existing) { existing?.journal ?: "" }

    // TWIN: web AddSleepDialog.tsx / iOS SleepScreen.swift AddSleepDialog.
    // Bound each component before summing: a negative minute must not subtract from valid hours.
    val hours = if (durHours.isBlank()) 0.0 else parseNumber(durHours)
    val minutes = if (durMins.isBlank()) 0.0 else parseNumber(durMins)
    val totalMin = if (hours != null && hours in 0.0..24.0 && minutes != null && minutes in 0.0..59.0) {
        // Rounded display prefills must not shorten an unchanged stored night (or its latency).
        val unchanged = roundedDuration != null && durHours == formatDecimalInput(kotlin.math.floor(roundedDuration / 60)) && durMins == formatDecimalInput(roundedDuration % 60)
        val total = if (unchanged) existing?.duration_min else hours * 60 + minutes
        total?.takeIf { it > 0 && it <= 1440 }
    } else null
    // Bedtime belongs to the previous calendar day when bedtime >= wake (string compare).
    val bedDate = runCatching {
        if (bedtime >= wakeTime) java.time.LocalDate.parse(nightOf).minusDays(1).toString() else nightOf
    }.getOrDefault(nightOf)
    // The night is wake − bed in times mode and the entered total in duration mode.
    // TWIN: web AddSleepDialog.tsx `durationMin` / iOS SleepScreen.swift latencyProblem; server resolve_duration.
    val nightMin = if (mode == "times") runCatching {
        java.time.Duration.between(
            java.time.OffsetDateTime.parse(sleepClockIso(bedDate, bedtime, existing?.sleep_start)),
            java.time.OffsetDateTime.parse(sleepClockIso(nightOf, wakeTime, existing?.sleep_end)),
        ).seconds / 60.0
    }.getOrNull() else totalMin
    val latencyValue = parseNumber(latency)
    val latencyProblem = when {
        latency.isBlank() -> null
        latencyValue == null || latencyValue !in 0.0..1440.0 -> "Enter a number from 0 to 1440."
        nightMin != null && latencyValue > nightMin -> "Time to fall asleep can't be longer than the night itself."
        else -> null
    }
    val validNumbers = latencyProblem == null && (mode == "times" || totalMin != null)

    val locked = createWrite?.editsLocked ?: busy
    val close = leaveGuard(createWrite, busy = busy, onDismiss = onDismiss)
    com.dossiermd.ui.design.FullPageForm(
        onDismissRequest = close,
        busy = busy,
        person = { Text(memberName.substringBefore(' ').ifBlank { "Person" }, modifier = Modifier.padding(horizontal = 12.dp), style = MaterialTheme.typography.labelLarge) },
        title = { Text(if (existing == null) "Log sleep" else "Edit night") },
        text = {
            androidx.compose.foundation.layout.Column(
                modifier = Modifier.fillMaxWidth(),
            ) {
                // Whatever the server rejected, said in the dialog rather than swallowed.
                FormActionMessage(error,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } },
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                val person = members.firstOrNull { it.id == memberId }
                if (existing == null && (members.size > 1 || person?.is_deceased == true)) Column(Modifier.padding(bottom = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (members.size > 1) {
                        MutedText("Person")
                        // Open while this person's night is unconfirmed: it never blocks another's.
                        ChipRow(personOptions(members), memberId, enabled = !busy) { if (it != memberId) onMemberChange(it) }
                    }
                    DeceasedNotice(person)
                }
                DateField("Night of (morning you woke)", nightOf, enabled = !locked) { if (!locked) { nightOf = it; changed = changed + setOf("night_of", "sleep_start", "sleep_end") } }
                Spacer(Modifier.height(8.dp))
                ChipRow(
                    options = listOf("times" to "Bed & wake time", "duration" to "Just how long"),
                    selected = mode,
                    enabled = !locked,
                    onSelect = { if (!locked) {
                        modeChanged = true
                        mode = it
                        changed = changed + setOf("sleep_start", "sleep_end", "tz_offset_min", "duration_min", "duration_basis")
                    } },
                )
                Spacer(Modifier.height(8.dp))
                if (mode == "times") {
                    TimeField("Bedtime", bedtime, enabled = !locked) { if (!locked) { bedtime = it; changed = changed + "sleep_start" } }
                    Spacer(Modifier.height(8.dp))
                    TimeField("Wake time", wakeTime, enabled = !locked) { if (!locked) {
                        if ((bedtime >= wakeTime) != (bedtime >= it)) changed = changed + "sleep_start"
                        wakeTime = it; changed = changed + "sleep_end"
                    } }
                } else {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        DecimalField(value = durHours, label = "Hours", onChange = { raw, _ -> durHours = raw; changed = changed + setOf("duration_min", "duration_basis") },
                            error = if (hours == null || hours !in 0.0..24.0) "Enter a number from 0 to 24." else null,
                            modifier = Modifier.weight(1f), enabled = !locked)
                        DecimalField(value = durMins, label = "Minutes", onChange = { raw, _ -> durMins = raw; changed = changed + setOf("duration_min", "duration_basis") },
                            error = if (minutes == null || minutes !in 0.0..59.0) "Enter a number from 0 to 59." else null,
                            modifier = Modifier.weight(1f), enabled = !locked)
                    }
                    if (totalMin == null) Text("Enter a duration greater than zero and no longer than 24 hours.", color = MaterialTheme.colorScheme.error)
                }
                Spacer(Modifier.height(12.dp))

                Text("Quality")
                Spacer(Modifier.height(4.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    (1..5).forEach { q ->
                        FilterChip(
                            enabled = !locked,
                            selected = quality == q,
                            onClick = { quality = if (quality == q) null else q; changed = changed + "quality" },
                            label = { Text(q.toString()) },
                        )
                    }
                }
                Spacer(Modifier.height(12.dp))

                DecimalField(value = latency, label = "Time to fall asleep (min)", onChange = { raw, _ -> latency = raw; changed = changed + "latency_min" },
                    error = latencyProblem,
                    modifier = Modifier.fillMaxWidth(), enabled = !locked)
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(
                    value = awakenings,
                    enabled = !locked,
                    onValueChange = { awakenings = it.filter { c -> c.isDigit() }; changed = changed + "awakenings" },
                    label = { Text("Awakenings") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(
                    value = nocturia,
                    enabled = !locked,
                    onValueChange = { nocturia = it.filter { c -> c.isDigit() }; changed = changed + "nocturia" },
                    label = { Text("Times up to pee") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(
                    value = journal,
                    enabled = !locked,
                    onValueChange = { journal = it; changed = changed + "journal" },
                    label = { Text("Journal") },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = {
            Button(
                modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                shape = RoundedCornerShape(12.dp),
                enabled = !locked && validNumbers,
                onClick = {
                    if (locked || !validNumbers) return@Button
                    val timed = mode == "times"
                    val sleepStart = if (timed) runCatching { sleepClockIso(bedDate, bedtime, existing?.sleep_start) }.getOrNull() else null
                    val sleepEnd = if (timed) runCatching { sleepClockIso(nightOf, wakeTime, existing?.sleep_end) }.getOrNull() else null
                    // Bed/wake clocks establish time in bed only. A note edit preserves the stored total.
                    val preserveTotal = existing != null && !modeChanged &&
                        "duration_min" !in changed
                    val durationMin = if (timed || preserveTotal) null else totalMin
                    val basis = if (preserveTotal) null else if (timed) "unknown" else "reported"
                    if (existing == null) {
                        onCreate(
                            SleepEntryCreate(
                                member_id = memberId,
                                night_of = nightOf,
                                sleep_start = sleepStart,
                                sleep_end = sleepEnd,
                                duration_min = durationMin,
                                duration_basis = basis,
                                quality = quality,
                                latency_min = latencyValue,
                                awakenings = awakenings.toIntOrNull(),
                                nocturia = nocturia.toIntOrNull(),
                                journal = journal.ifBlank { null },
                            ),
                        )
                    } else {
                        // Switching an already-timed night to duration-only must CLEAR its clock
                        // times, and Gson omits nulls — which the endpoint reads as "unchanged".
                        // `toBody(clear = …)` writes those two keys as explicit JSON nulls, so the
                        // night stops counting toward the schedule card and timedEfficiency.
                        onUpdate(
                            existing.id,
                            sleepEditPatch(SleepEntryUpdate(
                                night_of = nightOf,
                                sleep_start = sleepStart,
                                sleep_end = sleepEnd,
                                duration_min = durationMin,
                                duration_basis = basis,
                                quality = quality,
                                latency_min = latencyValue,
                                awakenings = awakenings.toIntOrNull(),
                                nocturia = nocturia.toIntOrNull(),
                                journal = journal.ifBlank { null },
                            ), changed),
                        )
                    }
                },
            ) { Text(if (busy) "Saving…" else "Save") }
        },
    )
}

/** Fetched sensor boundary. A retained all-excluded response cannot become a fresh stages-only score.
 * TWIN: iOS SleepScreen.swift / web SleepPage + NightDetailDialog. */
fun holisticSleepQualityFromReadings(entry: SleepEntryOut, hrRows: List<MeasurementOut>, spo2Rows: List<MeasurementOut>): HolisticSleepQuality? {
    val win=nightWindow(entry) ?: return null
    val hr=samplesInWindow(hrRows,win); val spo2=samplesInWindow(spo2Rows,win)
    if((hrRows+spo2Rows).any { measuredMillis(it.measured_at) in win.start..win.end } && hr.isEmpty() && spo2.isEmpty()) return null
    return holisticSleepQuality(entry,hr,spo2)
}

/** The "excluded from calculations" note over the sensor reads that LANDED. A read that is pending or
 *  failed contributes nothing and makes no claim (it is a [ReadFact], not an empty list). */
private fun sensorExclusionNote(vararg reads: ReadFact<List<MeasurementOut>>): String? =
    measurementExclusionNote(reads.flatMap { (it as? ReadFact.Known)?.value ?: emptyList() })
