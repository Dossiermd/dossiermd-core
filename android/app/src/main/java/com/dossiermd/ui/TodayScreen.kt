package com.dossiermd.ui

import com.dossiermd.data.newbornLogHistory
import com.dossiermd.data.pregnancyHistory
import com.dossiermd.data.workoutSessionHistory
import com.dossiermd.ui.design.Switch
import kotlinx.coroutines.ensureActive

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PushPin
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.MonitorWeight
import androidx.compose.material.icons.outlined.PushPin
import androidx.compose.material.icons.outlined.Spa
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconToggleButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewModelScope
import com.dossiermd.data.EventOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.TreatmentCycleOut
import com.dossiermd.data.offline.mayBeIn
import com.dossiermd.ui.design.AddTarget
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.HouseholdRail
import com.dossiermd.ui.design.ModalBottomSheet
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.SegmentedControl
import com.dossiermd.ui.design.SheetHeader
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.UndoHost
import com.dossiermd.ui.design.ValueUnit
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.zipKnown
import com.dossiermd.ui.theme.Breakpoint
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.SheetShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import java.time.LocalDate
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.conflate
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit

/**
 * Today — the first tab: what is due, one-tap logs, the day's figures and what is coming
 * up, for the selected person. It replaced Home's dashboard body; Home's reusable pieces (the rail,
 * the household check, the offline queue, Getting started) are used from where they live.
 *
 * Every card is its own read with its own state, and a card says "nothing" — by hiding itself, or
 * by its empty copy when pinned — only from a read that SUCCEEDED. A failed read puts the shared
 * [SectionReadError] line where the card's content would be, so a person is never told nothing is
 * due because a request timed out.
 */
@Composable
fun TodayScreen(
    vm: MainViewModel,
    session: Session,
    today: LocalDate,
    onOpen: (String) -> Unit,
    onQuickLog: (AddTarget, memberId: String?) -> Unit,
    onLogReading: (String) -> Unit,
    onRetryOffline: (() -> Unit)? = null,
    nowMillis: () -> Long = System::currentTimeMillis,
    captureInstant: () -> String = { java.time.Instant.now().toString() },
    healthAccess: (suspend () -> com.dossiermd.health.HealthConnectAccess)? = null,
) {
    RegimenDisplayOwner(vm.repo, session, !vm.locked) {
        TodayScreenContent(vm, session, today, onOpen, onQuickLog, onLogReading, onRetryOffline ?: { vm.reloadSession() }, nowMillis, captureInstant,
            healthAccess ?: { vm.repo.health.presentationAccess() })
    }
}

/** [read], refusing an answer from the phone's saved copy, which can be empty or behind. */
internal suspend fun <T> fromServer(read: suspend () -> T): T {
    val answer = withReadObservation(read)
    if (answer.observation.failure != null) throw com.dossiermd.data.offline.KnownOfflineException()
    return answer.value
}

@Composable
private fun TodayScreenContent(
    vm: MainViewModel,
    session: Session,
    today: LocalDate,
    onOpen: (String) -> Unit,
    onQuickLog: (AddTarget, memberId: String?) -> Unit,
    onLogReading: (String) -> Unit,
    onRetryOffline: () -> Unit,
    nowMillis: () -> Long,
    captureInstant: () -> String,
    healthAccess: suspend () -> com.dossiermd.health.HealthConnectAccess,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    androidx.compose.runtime.key(repo, session.me.id, fid, session.role) {
    val selfId = session.selfMemberId
    // What the account holds is read only while setup may open by itself or the first steps are listed.
    val setupMayOpen = WelcomeWizard.mayBeDue(session)
    val gsActive = setupMayOpen || firstStepsWanted(session)
    val offline = OfflineState.offline
    val editable = canEdit(session)
    val zone = displayZone()
    var householdRefresh by remember { mutableStateOf(0) }
    // Its own retry key, not the household's: re-keying the roster on every household retry dropped
    // it for the retry's round trip, and with it the selection (below).
    var rosterRetry by remember { mutableStateOf(0) }
    val members by load(fid to rosterRetry) { repo.api.members(fid) }
    // Whether the account is new. Only the server can say so: offline these fail, and a wait is not "none".
    val records by featureLoad(session, emptyList(), fid to setupMayOpen) { if (setupMayOpen) fromServer { repo.api.records(fid, limit = 1) } else emptyList() }
    val favoriteHubs = HubShortcutFavorites.favorites(session)
    val hubRecords by load(listOf(fid, favoriteHubs, session.flag("condition_hubs"), offline,
        RecordExplanationsRefresh.version, HubsRefresh.layout, HubShortcutsRefresh.version)) {
        if (!session.flag("condition_hubs") || favoriteHubs.isEmpty()) HubFavoriteSnapshot(emptyList(), emptyMap())
        else {
            val epoch = HubLauncherShortcuts.sessionEpoch()
            val list = readFamilyHubs(repo, fid)
            val resolved = resolveHubFavorites(repo.api, fid, favoriteHubs, list)
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            HubShortcutFavorites.rememberAliases(resolved.aliases, session, epoch, resolved.needKey, resolved.removed)
            resolved
        }
    }
    val documents by featureLoad(session, listOf("documents"),fid to gsActive) { if (gsActive) fromServer { repo.api.documents(fid, limit = 1) } else emptyList() }
    val medications by featureLoad(session, listOf("medications"), fid to gsActive) { if (gsActive) fromServer { repo.api.supplements(fid, includeInactive = true, kind = "medication") } else emptyList() }
    val measurements by load(listOf(fid to gsActive, displayZone().id)) {
        if (gsActive) fromServer { repo.api.measurements(fid, limit = 50) } else emptyList()
    }
    val labPanels by featureLoad(session, listOf("labs"), fid to gsActive) { if (gsActive) fromServer { repo.api.labPanels(fid, limit = 1).body() ?: throw java.io.IOException("Lab results unavailable") } else emptyList() }
    val roster = members?.getOrNull()
    // The shell validates the selection against its own roster; Today's only confirms it. While
    // Today's roster is pending or has failed the selection stands: falling back to the signed-in
    // person drew their day, dose rings live, under a caregiver who had chosen someone else. Only
    // with no selection, or one a roster that answered does not hold, is it the signed-in person.
    val selectedId = ActivePerson.memberId?.takeIf { id -> roster == null || roster.any { it.id == id } } ?: selfId
    val selected = roster?.firstOrNull { it.id == selectedId }
    // "You" for the signed-in person's own day; a relative's first name otherwise.
    val firstName = if (selectedId != null && selectedId == selfId) null else selected?.display_name?.substringBefore(" ")
    val identity = HomeTransitionIdentity(repo, session.me.id, fid, selectedId)
    val household = if (offline) null else androidx.compose.runtime.key(homeSignalRosterKey(roster), today, householdRefresh, displayZone().id) {
        featureLoad(session, emptyList(), Unit) { roster?.let { loadHomeHouseholdSignals(repo, fid, it, today) }
            ?: throw java.io.IOException("Household profiles unavailable") }
    }.value
    // Very high blood pressure and very low glucose, for everyone here: the first thing on Today.
    var urgentRetry by remember { mutableStateOf(0) }
    val urgentCheck = remember(repo, session.me.id, fid) { UrgentCheck() }
    val urgentDay by rememberUpdatedState(today)
    val urgentOffline by rememberUpdatedState(offline)
    LaunchedEffect(urgentCheck, zone.id) {
        // Conflated, never restarted: a sync that keeps saving readings can't stop a check from
        // finishing, and one more runs after it.
        snapshotFlow { listOf(MeasurementsRefresh.version, urgentRetry, OfflineState.recoveryVersion, urgentDay, urgentOffline) }
            .conflate().collect {
                // Three days hold every reading of the last 48 hours.
                val window = measurementFetchBounds(TimeRangeSel("custom", urgentDay.minusDays(2).toString(), urgentDay.toString()), zone)
                urgentCheck.run { metric -> repo.familyMeasurementSummaries(fid, metric, window) }
            }
    }
    // The last roster that answered, so a failed re-read of it never hides a prompt.
    val urgentPeople = remember(urgentCheck) { arrayOf(emptyList<MemberDto>()) }
    if (roster != null) urgentPeople[0] = roster
    val urgent = urgentPrompts(
        urgentCheck.summaries,
        urgentPeople[0].filterNot { it.is_deceased }.map { it.id }.toSet(),
        nowMillis(),
    )
    val glucoseUnit = glucoseDefaultUnit(session.me.country)
    var eventsRetry by remember { mutableStateOf(0) }
    val events by load(fid to eventsRetry) { repo.api.events(fid) }
    // Above the person key below, and ONE per account and family — the same one Regimen uses
    // (MainViewModel.doseLogFor). A dose still in its undo window (or on the wire) survives a switch
    // of person and back, and the Due-now row opening its regimen, and so do its guards. Keyed per
    // person (or per screen), the other view mounted a fresh state that had never heard of the dose —
    // its row stayed "due" and enabled and a second tap logged it twice.
    val doseLog = rememberDoseLog(vm, session)
    val undo = doseLog.undo
    // One observer of the durable queue: the offline "Waiting to send" card and Due now's queued
    // counts (Regimen's regimenQueuedCounts, the same projection) read the same snapshot.
    val pendingWrites = rememberPendingWrites(repo, fid, session.me.id)
    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    val doseCaptures = captureRead.writes
    // Offline only, from the vault. This aggregate uses the same self-only private-name
    // policy as AllEntriesScreen; iOS has no multi-domain queued-entry feed.
    val queueRegimens by load(fid to offline) { if (offline) repo.api.supplements(fid) else emptyList() }
    // Projected once per queue snapshot and answer, not on each of Today's read landings.
    val queuedProjection = remember(pendingWrites, session, queueRegimens, vm.locked) {
        // Until that read has answered, a queued dose is drawn by the projection's own no-metadata
        // branch ("Dose taken"), never under a name guessed from a read that has not landed.
        val regimensById = when (val names = queueRegimens.readFact()) {
            is ReadFact.Known -> names.value
                .filter { aggregateRegimenVisible(it, session.selfMemberId, !vm.locked, false) }.associateBy { it.id }
            else -> emptyMap()
        }
        projectQueuedEntries(pendingWrites, session, regimensById)
    }

    var prefs by remember { mutableStateOf<TodayPrefs?>(null) }
    var usage by remember { mutableStateOf<List<QuickLogPick>?>(null) }
    LaunchedEffect(session.me.id) {
        prefs = TodayPrefs.decode(readSessionPref { repo.tokens.todayPrefsRaw(session.me.id) })
        // A viewer is never offered Quick log, so there is nothing to rank.
        usage = if (editable) decodeQuickLogUsage(readSessionPref { repo.tokens.quickLogUsageRaw(session.me.id) }) else emptyList()
    }
    val prefsWrites = remember { Mutex() }
    fun savePrefs(next: TodayPrefs) {
        prefs = next
        // The ViewModel scope, so a change made just before leaving the tab is still written; the
        // lock is FIFO, so two quick toggles land in the order they were made, the later one last.
        vm.viewModelScope.launch {
            // Best effort, as the shell's quick-log pick is: a store that cannot be written (a full
            // disk) loses this edit, never the app — uncaught in the ViewModel scope it crashed it.
            try {
                prefsWrites.withLock { repo.tokens.setTodayPrefsRaw(session.me.id, next.encode()) }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
            }
        }
    }
    // Only a LOCAL person is written into (the quickAddPerson rule): Quick log offers them nothing
    // and their doses cannot be ticked, as Regimen refuses a linked person outright.
    val rosterResolved = members?.isSuccess == true
    val localPersonId = if (rosterResolved) {
        roster?.firstOrNull { it.id == selectedId && it.linked_unit_name == null }?.id
    } else selectedId

    val homeDate = fmtDayHeading(today.toString())
    val foldableHeader = LocalConfiguration.current.screenWidthDp.dp.let { width ->
        width >= Breakpoint.rail && width < Breakpoint.twoPane
    }
    val solo = soloMembers(session.usage)
    val largeText = LocalDensity.current.fontScale >= 1.6f
    var editOpen by remember { mutableStateOf(false) }
    // The undo bar outranks the offline pair: a dose ticked offline still needs its window to run,
    // and the window only runs while UndoHost is composed.
    val footer: (@Composable RowScope.() -> Unit)? = when {
        undo.pending != null -> ({ UndoHost(undo, vm.viewModelScope, Modifier.weight(1f)) })
        offline -> ({
            Button(
                onClick = { selectedId?.let(onLogReading) },
                enabled = selectedId != null,
                modifier = Modifier.weight(1f),
            ) { Text("Log a reading anyway") }
            OutlinedButton(onClick = onRetryOffline) { Text("Retry") }
        })
        else -> null
    }
    ScreenColumn(
        "Today",
        aboveTitle = if (foldableHeader) ({
            HomeResultTransition(
                state = members,
                identity = identity,
                modifier = Modifier.fillMaxWidth(),
                loading = { semanticsCurrent -> HomeFoldablePersonSkeleton(semanticsCurrent) },
            ) { loaded ->
                val loadedRoster = loaded.getOrNull()
                HomeFoldablePersonSlot {
                    if (loadedRoster != null) PersonChip(repo, fid, loadedRoster, selectedId)
                }
            }
        }) else null,
        titleVariant = when {
            foldableHeader -> ScreenTitleVariant.PROMINENT
            solo -> ScreenTitleVariant.SOLO_HOME
            else -> ScreenTitleVariant.HOME
        },
        eyebrow = homeDate,
        eyebrowAsLabel = false,
        footer = footer,
        below = if (foldableHeader || solo) null else ({
            // Due and overdue dots come only from a calendar read that answered. Until then the rail
            // marks nobody as due, and says nothing about it: Coming up carries the calendar's state.
            val scheduled = when (val calendar = events.readFact()) {
                is ReadFact.Known -> calendar.value.filter { it.status == "scheduled" }
                else -> emptyList()
            }
            HomeResultTransition(
                state = members,
                identity = identity,
                loading = { semanticsCurrent -> HomePeopleSkeleton(semanticsCurrent) },
            ) { loaded ->
                // A roster that failed draws no rail; Worth a look says so and offers the retry.
                loaded.getOrNull()?.let { loadedRoster ->
                    HouseholdRail(
                        people = railPeople(loadedRoster, today, scheduled, household?.getOrNull(), urgent, glucoseUnit),
                        selectedId = selectedId,
                        onSelect = { ActivePerson.memberId = it.id },
                        avatar = { person ->
                            MemberAvatar(
                                repo, fid, person.id, person.name,
                                loadedRoster.find { it.id == person.id }?.has_photo == true,
                                size = Space.iconTile,
                                photoScanStatus = loadedRoster.find { it.id == person.id }?.photo_scan_status,
                            )
                        },
                    )
                }
            }
        }),
    ) {
        UrgentReadings(
            urgent, urgentPeople[0], glucoseUnit,
            failed = members?.isFailure == true || urgentCheck.failed,
            onOpen = { onOpen("measurements/${android.net.Uri.encode(it.memberId)}?metric=${urgentReadingMetric(it.urgency.trigger)}") },
            onRetry = {
                urgentRetry++
                if (members?.isFailure == true) rosterRetry++
            },
        )
        if (!offline) RecoveryPhrasePromptCard(session) { onOpen("security") }
        HealthConnectPrompt(vm, session, offline, healthAccess) { onOpen(Dest.Health.route) }
        if (!offline) MfaPromptCard(session.me, onSetUp = { onOpen(Dest.SignInProtection.route) },
            onNotNow = { vm.markOnboarding(MFA_PROMPT_ONBOARDING_KEY, "skipped") })
        if (offline) OfflineHomeContent(queuedProjection, roster.orEmpty())
        // Switched off, a page's read never runs: that is "none". Not knowing yet is a wait.
        val readings = measurements?.getOrNull()
        fun <T> whenOn(flag: String, items: List<T>?): List<T>? =
            if (session.flag(flag) || session.flagResolution != com.dossiermd.data.FlagResolution.RESOLVED) items else emptyList()
        val files = whenOn("documents", documents?.getOrNull())
        val medicines = whenOn("medications", medications?.getOrNull())
        val labs = whenOn("labs", labPanels?.getOrNull())
        // A private entry this phone can't open is left out of the answer, but the account holds it.
        val held = { resource: String -> PrivateOmitted.has(listOf(resource), null) }
        if (!offline) {
            OpenWelcomeSetupWhenNew(session, listOf(records?.getOrNull(), readings, files, medicines, labs), roster,
                holdsPrivate = listOf("records", "documents", "supplements", "lab-panels").any(held))
            // A step counts as open until the server has said otherwise, so the card waits for every answer.
            if (firstStepsWanted(session) && readings != null && files != null && medicines != null && labs != null && roster != null) {
                val done = buildSet {
                    if (medicines.isNotEmpty() || held("supplements")) add("medication")
                    if (labs.isNotEmpty() || held("lab-panels")) add("lab")
                    if (roster.size > 1) add("person")
                    if (files.isNotEmpty() || held("documents")) add("document")
                    if (readings.isNotEmpty()) add("reading")
                    if (readings.any { it.source_id != null && !isUserEntered(it.source) }) add("device")
                }
                FirstStepsCard(session, done, onStep = { step ->
                    if (step == "device") onOpen(Dest.Integrations.route)
                    else firstStepTarget(session, step)?.let { onQuickLog(it, selfId) }
                }, onHide = {
                    vm.viewModelScope.launch {
                        runCatching { vm.saveProfile(com.dossiermd.data.ProfileUpdate(onboarding = mapOf(FIRST_STEPS_KEY to "skipped"))) }
                    }
                })
            }
        }
        // Nothing below renders until the person's own edits are known: a hidden card must never
        // flash in and out while the store is read.
        val shown = prefs
        // Worth a look — the household check's flagged form, not pinnable. It covers
        // everyone, so it sits outside the person key.
        val householdResult = if (members == null) null else household
        val worthALook = householdResult?.getOrNull()?.featured != null ||
            householdStatusLine(householdResult, members?.isFailure == true, offline, flaggedOnly = true) != null
        val shortcuts = when (val hubs = hubRecords.readFact()) {
            is ReadFact.Known -> pinnedHubs(favoriteHubs, hubs.value.hubs, hubs.value.aliases)
            else -> null
        }
        if (shown != null && shortcuts != null && session.flag("condition_hubs") && shown.shows(TodayCard.SHORTCUTS, shortcuts.isNotEmpty())) {
            SectionCard("Shortcuts") {
                shortcuts.forEach { hub ->
                    RowItem(hub.title, hubSubtitle(hub), onClick = { onOpen(hubRoute(hub.id)) })
                }
            }
        }
        if (shown != null && shown.shows(TodayCard.WORTH_A_LOOK, worthALook)) {
            HomeHouseholdCard(
                householdResult, members?.isFailure == true,
                selected = null, selectedName = firstName ?: "You", onOpenSelected = {},
                onOpenPerson = { id -> onOpen("measurements/${android.net.Uri.encode(id)}?metric=blood_pressure") },
                // Re-reads the household signal; the roster only when it is the read that failed.
                onRetry = {
                    householdRefresh++
                    if (members?.isFailure == true) rosterRetry++
                },
                offline = offline, flaggedOnly = true,
            )
        }

        // Everything below reads for ONE person. `load` keeps its last answer while a new key runs,
        // so without this key a switch of person went on showing the previous person's doses — with
        // live rings — until each new read landed. Keyed, every read and card starts over.
        androidx.compose.runtime.key(selectedId) {
        // --- Due now. The settle re-key IS the intake read's key: a settle (whichever person's
        // dose it was) changes `settledWrites`, the key moves, the read runs again — and a person
        // mounted after the settle reads fresh anyway. There is no effect to replay an old settle
        // on re-entry (the hazard Regimen's `appliedSettles` watermark guards). The read goes through
        // the dose state, because its answer is what releases a settled dose's guard.
        var dueRetry by remember { mutableStateOf(0) }
        val medicationsOn = session.flag("medications")
        val supplementsOn = session.flag("supplements")
        val supplements by load(listOf(fid, dueRetry, SupplementsRefresh.version, medicationsOn, supplementsOn)) {
            if (selectedId == null || (!medicationsOn && !supplementsOn)) emptyList()
            else repo.api.supplements(fid, selectedId, includeInactive = false, kind = null)
                .filter { if (it.kind == "medication") medicationsOn else supplementsOn }
        }
        // Every regimen's OWN day (doseReadWindow): today alone in the common case, widened when a
        // schedule in another zone is already on another date — its doses are filed on that day.
        // Only a regimen list that ANSWERED can widen it; until then there are no rows to count.
        val intakeWindow = when (val listed = supplements.readFact()) {
            is ReadFact.Known -> doseReadWindow(listed.value, today)
            else -> today to today
        }
        val todayIntakes by load(listOf(fid, today, doseLog.settledWrites, dueRetry, SupplementsRefresh.version, intakeWindow)) {
            if (selectedId == null) emptyList()
            else doseLog.readIntakes(selectedId) {
                repo.api.supplementIntakes(
                    fid, null, selectedId, intakeWindow.first.toString(), intakeWindow.second.toString(), null,
                )
            }
        }
        // The outcome sentence of THIS person's doses only. The dose state spans people, so a dose of
        // Robert's that settles while Maya is shown waits in it, and is taken when Robert's cards mount
        // again — never shown on Maya's, and never cleared by her own settle.
        var doseMessage by remember { mutableStateOf<String?>(null) }
        LaunchedEffect(doseLog.settledWrites) {
            selectedId?.let { id -> doseLog.takeOutcomeFor(id)?.let { doseMessage = it.text } }
        }
        val treatmentsOn = session.flag("treatments")
        val treatments by load(listOf(fid, dueRetry, treatmentsOn)) {
            if (!treatmentsOn || selectedId == null) emptyList() else repo.api.treatmentCycles(fid, selectedId)
        }

        // --- Quick log: pinned metrics are the selected person's favourites (the Trends pin). A
        // viewer never sees Quick log, so the read is skipped for them.
        var rangesRetry by remember { mutableStateOf(0) }
        val ranges by load(listOf(fid, editable, rangesRetry)) {
            if (!editable || selectedId == null) emptyList() else repo.api.metricRanges(fid, selectedId)
        }

        // --- The day so far: each tile its own read, three at a time across Today and
        // Trends (trendSummaryPermits). A read for a feature that is off answers null: no tile, no
        // failure.
        var dayRetry by remember { mutableStateOf(0) }
        val since = today.minusDays(13)
        val measurementWindow = measurementFetchBounds(TimeRangeSel("custom", since.toString(), today.toString()), zone)
        val sinceInstant = measurementWindow.start
        val todayWaterWindow = measurementFetchBounds(TimeRangeSel("custom", today.toString(), today.toString()), zone)
        val sleepOn = session.flag("sleep")
        val nutritionOn = session.flag("nutrition")
        val exerciseOn = session.flag("exercise")
        val dayKey = listOf(fid, today, dayRetry)
        // Whether each saved-copy read BEGAN on the device's saved copy (see dayRead): only then was a
        // timeout the copy still opening. One that began on the network timed out on the network.
        val fromSavedCopy = remember { java.util.concurrent.ConcurrentHashMap<String, Boolean>() }
        val sleepRead by load(dayKey + sleepOn) {
            dayRead(sleepOn, selectedId, { fromSavedCopy["sleep"] = it }) {
                repo.api.sleepEntries(fid, it, since.toString(), today.toString(), null)
            }
        }
        val stepsRead by load(listOf(dayKey + "steps", displayZone().id)) {
            dayRead(true, selectedId, { fromSavedCopy["steps"] = it }) {
                measurementRequestBounds(start = sinceInstant, end = measurementWindow.end, tz = measurementWindow.tz).let { measurementBounds -> repo.api.measurements(fid, it, metricType = "steps", start = measurementBounds.start, end = measurementBounds.end, tz = measurementBounds.tz) }
            }
        }
        // Hydration is logged from Nutrition, and the tile opens it, so it rides the nutrition flag.
        // The steps tile's figures are complete summaries — the 14 account days and today.
        val stepsWindowSummary by load(listOf(dayKey + "steps-window", displayZone().id)) {
            if (selectedId == null) SummaryState.Unavailable()
            else repo.measurementSummaryState(fid, summaryScope(selectedId, "steps", null, null, measurementWindow))
        }
        val stepsTodaySummary by load(listOf(dayKey + "steps-today", displayZone().id)) {
            if (selectedId == null) SummaryState.Unavailable()
            else repo.measurementSummaryState(fid, summaryScope(selectedId, "steps", null, null, todayWaterWindow))
        }
        val waterRead by load(listOf(dayKey + nutritionOn + "water", displayZone().id)) {
            dayRead(nutritionOn, selectedId, { fromSavedCopy["water"] = it }) {
                measurementRequestBounds(start = sinceInstant, end = measurementWindow.end, tz = measurementWindow.tz).let { measurementBounds -> repo.api.measurements(fid, it, metricType = "other", start = measurementBounds.start, end = measurementBounds.end, tz = measurementBounds.tz) }
            }
        }
        val goalRead by load(dayKey + nutritionOn + "goal") {
            dayRead(nutritionOn, selectedId) { repo.api.nutritionGoal(fid, it) }
        }
        val foodRead by load(dayKey + nutritionOn + "food") {
            dayRead(nutritionOn, selectedId, { fromSavedCopy["food"] = it }) { repo.foodHistory(fid, it, since.toString(), today.toString()) }
        }
        val glucoseRead by load(listOf(dayKey + "glucose", displayZone().id)) {
            dayRead(true, selectedId, { fromSavedCopy["glucose"] = it }) {
                measurementRequestBounds(start = sinceInstant, end = measurementWindow.end, tz = measurementWindow.tz).let { measurementBounds -> repo.api.measurements(fid, it, metricType = "blood_glucose", start = measurementBounds.start, end = measurementBounds.end, limit = 1, tz = measurementBounds.tz) }
            }
        }
        val exerciseRead by load(dayKey + exerciseOn) {
            dayRead(exerciseOn, selectedId) { repo.api.workoutSessionHistory(fid, it, since.toString(), today.toString()).completeOrThrow() }
        }

        // --- Life stages.
        var lifeRetry by remember { mutableStateOf(0) }
        val cycleOn = session.flag("cycle")
        val pregnancyOn = session.flag("pregnancy")
        val newbornOn = session.flag("newborn")
        val lifeKey = listOf(fid, lifeRetry)
        val cycleLogs by load(lifeKey + cycleOn) {
            if (!cycleOn || selectedId == null) null else repo.api.cycleLogs(fid, selectedId, today.minusDays(365).toString(), null)
        }
        // Switched off by the operator, the pregnancy API refuses and there is no pregnancy data to
        // know: a KNOWN "no pregnancy", so the cycle card still draws. Hidden only by this person
        // (Session.flag's hidden_features half), their pregnancy still exists and pauses the cycle's
        // predictions, so it is read.
        val pregnancyOperatorOn = session.operatorFlag("pregnancy")
        val pregnancies by load(lifeKey + cycleOn + pregnancyOn + pregnancyOperatorOn) {
            when {
                (!cycleOn && !pregnancyOn) || selectedId == null -> null
                !pregnancyOperatorOn -> emptyList<PregnancyOut>()
                else -> repo.api.pregnancyHistory(fid, selectedId).completeOrThrow()
            }
        }
        // Whether ovulation is suppressed, for the cycle card (below): a failure is not "no".
        val cyclePreference by load(lifeKey + cycleOn + "pref") {
            if (!cycleOn || selectedId == null) null else repo.api.cyclePreference(fid, selectedId)
        }
        val newbornLogs by load(lifeKey + newbornOn) {
            // Newest first: the collected window always holds today and the last feed.
            if (!newbornOn || selectedId == null) null else repo.api.newbornLogHistory(fid, selectedId).items
        }

        if (shown != null) {
            // Due now. Rows come only from a regimen list that answered. While today's
            // intakes are not known, each due row says "Might already be taken" (intakesKnown =
            // false), never "Due", and the header states no count.
            val regimensRead = supplements?.map { items -> items.filter { aggregateRegimenVisible(it, session.selfMemberId, !vm.locked, false) } }.readFact()
            val rawIntakesRead = todayIntakes.readFact()
            val doseProjection = remember(fid, session.me.id, selectedId) { com.dossiermd.data.offline.PendingProjection<SupplementIntakeOut>() }
            val captureWrites = doseCaptures + doseLog.provisionalWrites(fid)
            val regimens = when (regimensRead) {
                is ReadFact.Known -> regimensRead.value
                else -> emptyList() // Used only for local projection; failed/pending reads stay unknown below.
            }
            val unconfirmedDose = projectIntakes(emptyList(), captureWrites.filter { it.confirmedId == null }, regimens, fid, today).isNotEmpty()
            val intakeBaseline = doseProjection.baseline(todayIntakes?.getOrNull(), !captureRead.ready || unconfirmedDose, todayIntakes?.isFailure == true)
            val projectedWrites = doseProjection.update(captureWrites, intakeBaseline.orEmpty().map { it.id }.toSet())
            OnCaptureConfirmed(doseCaptures, fid, setOf("supplement_intake")) { dueRetry++ }
            LaunchedEffect(doseCaptures) { doseLog.handoff(doseCaptures.map { it.idempotencyKey }.toSet()) }
            val projectedIntakes = projectIntakes(intakeBaseline.orEmpty(), projectedWrites, regimens, fid, today)
            val intakesRead = if (intakeBaseline != null) ReadFact.Known(intakeBaseline) else rawIntakesRead.let { if (it is ReadFact.Known) ReadFact.Pending else it }
            // "Due now" is what is due: a regimen whose schedule skips today (its "Not due today"
            // placeholder, RegimenDoseRow.offDay) is not listed here; the regimen screen keeps it.
            val rows = when (regimensRead) {
                is ReadFact.Known -> {
                    // The queue projected onto each regimen's own day (Regimen's projection).
                    when (intakesRead) {
                        is ReadFact.Known -> regimenDoseRows(regimensRead.value, projectedIntakes, today)
                        else -> regimenDoseRows(regimensRead.value, projectedIntakes, today, intakesKnown = false)
                    }
                }
                else -> emptyList()
            }.filterNot { it.offDay }
            val takenLine = when (val counted = zipKnown(regimensRead, intakesRead) { r, _ -> dosesTakenLine(r, projectedIntakes, today) }) {
                is ReadFact.Known -> counted.value
                else -> null
            }
            val treatmentDay = treatments?.getOrNull()?.let { treatmentDayLabel(it, today) }
            // The items running low or out (web TodayDoses' "Running low"), from the same visible
            // list — so a private item only while the page shows it — and only once it answered.
            val runningLow = when (regimensRead) {
                is ReadFact.Known -> runningLowRows(regimensRead.value)
                else -> emptyList()
            }
            // A ring writes at once, so someone else's needs the roster's word that they are a local
            // person; the signed-in person's own `/me` has already vouched for.
            val canTick = editable && localPersonId != null && (rosterResolved || selectedId == selfId)
            // Their own family looks after a linked person's doses: known only once the roster answered.
            val linkedPerson = rosterResolved && localPersonId == null
            var dueDose by remember { mutableStateOf<DueDoseTarget?>(null) }
            fun openRegimen(regimen: SupplementOut) = onOpen(regimenSearchRoute(regimen.kind, regimen.member_id, regimen.id)
                ?: "${if (regimen.kind == "medication") "medications" else "supplements"}/$selectedId")
            if (shown.shows(TodayCard.DUE_NOW, supplements?.isFailure == true || rows.isNotEmpty() || treatmentDay != null || runningLow.isNotEmpty())) {
                TodayDueNow(
                    whose = firstName,
                    supplementsRead = supplements,
                    treatmentsRead = treatments,
                    rows = rows,
                    takenLine = takenLine,
                    treatmentDay = treatmentDay,
                    runningLow = runningLow,
                    message = doseMessage,
                    rowEnabled = { id -> canTick && !doseLog.blockedFor(id) },
                    onLog = { regimen ->
                        if (canTick && supplements?.isSuccess == true) doseLog.defer(listOf(regimen to 1), captureInstant())
                    },
                    // Every row, a logged one too, opens the sheet: it is about the item, which may
                    // have another dose due. The item's own page is one tap further.
                    onOpenRow = { row ->
                        // A roster still loading, or failed, opens it too: the sheet says so and waits.
                        if (editable && !linkedPerson) {
                            // A tapped reminder still waiting for the roster must not replace this sheet later.
                            PendingDose.open = null
                            dueDose = DueDoseTarget(row.regimen.member_id, row.regimen)
                        } else openRegimen(row.regimen)
                    },
                    onOpenRegimen = ::openRegimen,
                    onOpenTreatments = { onOpen("treatments") },
                    onRetry = { dueRetry++ },
                )
            }
            // A tapped dose reminder, handed on by the shell (PendingDose). One for nobody who can be
            // logged for here is dropped, once the roster has answered.
            LaunchedEffect(PendingDose.open, canTick, rosterResolved) {
                val memberId = PendingDose.open ?: return@LaunchedEffect
                if (memberId == selectedId && canTick) dueDose = DueDoseTarget(memberId)
                else if (!rosterResolved) return@LaunchedEffect
                PendingDose.open = null
            }
            dueDose?.let { target ->
                // Once confirmed it stays so: a later roster read that fails must not lock a form being filled in.
                var confirmed by remember(target) { mutableStateOf(canTick) }
                LaunchedEffect(target, canTick, linkedPerson) {
                    if (canTick) confirmed = true
                    else if (linkedPerson && !confirmed) { dueDose = null; target.item?.let(::openRegimen) }
                }
                DueDoseSheet(
                    repo, session, doseLog, target, today.toString(), memberName = firstName,
                    // An as-needed item always has another dose to log. Without today's intakes nobody can say.
                    answeredRows = rows.filter { it.regimen.id == target.item?.id }
                        .takeIf { it.isNotEmpty() && intakesRead is ReadFact.Known }
                        ?.let { own -> if (own.any { it.actionable || dueTargetOn(it.regimen, today) == null }) emptyList() else own },
                    onOpenItem = { dueDose = null; openRegimen(it) },
                    onDismiss = { dueDose = null },
                    onSnoozed = { doseMessage = it },
                    person = if (canTick || confirmed) ReadFact.Known(Unit) else members?.exceptionOrNull()?.let { ReadFact.Unavailable(it) } ?: ReadFact.Pending,
                    onRetryPerson = { rosterRetry++ },
                )
            }
            // A committed dose whose answer was lost stays held, with Retry, wherever it shows.
            doseLog.RetainedDoses(selectedId)
            RefusedIntakeReceipts(repo, pendingWrites, regimens, fid, selectedId)

            // Quick log — only for someone who can write, and only into a local person.
            // Pinned readings join the add sheet's targets once the favourites read has answered.
            // Pending, the card says "Loading…"; failed, it offers the add sheet's own targets and
            // Edit Today still counts this person's chosen readings as theirs (`pinnedKnown`).
            val pinnedKeys = when (val favourites = ranges.readFact()) {
                is ReadFact.Known -> pinnedMetricKeys(favourites.value, selectedId)
                else -> emptyList()
            }
            val candidates = quickLogCandidates(
                quickAddTargets(session, localPersonId, rosterResolved),
                pinnedKeys,
                localPersonId,
            )
            val picks = usage
            val quickTiles = if (ranges == null || picks == null) null
                else rankQuickLogTargets(candidates, picks, nowMillis(), shown)
            // Nothing to offer at all (a linked person) hides the card even when pinned: there is no
            // honest empty line for it. Candidates but no tiles is Chosen mode with none of the
            // choices on offer here — a pinned card then says how to choose.
            if (editable && candidates.isNotEmpty() && shown.shows(TodayCard.QUICK_LOG, !quickTiles.isNullOrEmpty())) {
                TodayQuickLog(
                    tiles = quickTiles,
                    caption = when {
                        shown.quickMode == QUICK_MODE_CHOSEN -> "Your choice"
                        firstName == null -> "What you log most"
                        else -> "What $firstName logs most"
                    },
                    columns = if (largeText) 2 else 4,
                    favouritesFailed = ranges?.isFailure == true,
                    onPick = { target -> onQuickLog(target, localPersonId) },
                    onChoose = { editOpen = true },
                    onRetry = { rangesRetry++ },
                )
            }

            OnCaptureConfirmed(doseCaptures, fid, setOf("measurement", "sleep", "food_entry", "meal_preset_log")) { dayRetry++ }
            val waterProjection = remember(fid, session.me.id, selectedId) { com.dossiermd.data.offline.PendingProjection<com.dossiermd.data.MeasurementOut>() }
            val sleepProjection = remember(fid, session.me.id, selectedId) { com.dossiermd.data.offline.PendingProjection<com.dossiermd.data.SleepEntryOut>() }
            val foodProjection = remember(fid, session.me.id, selectedId) { com.dossiermd.data.offline.FoodProjection() }
            val member = selectedId.orEmpty()
            val unconfirmed = doseCaptures.filter { it.confirmedId == null && it.failureStatus == null }
            val waterBaseline = waterProjection.baseline(waterRead?.getOrNull(), !captureRead.ready || com.dossiermd.data.offline.projectHydration(emptyList(), unconfirmed, fid, member, today.toString(), todayWaterWindow).isNotEmpty(), waterRead?.isFailure == true)
            val sleepBaseline = sleepProjection.baseline(sleepRead?.getOrNull(), !captureRead.ready || com.dossiermd.data.offline.projectSleep(emptyList(), unconfirmed, fid, member).isNotEmpty(), sleepRead?.isFailure == true)
            // Read-safe: a failed read is `foodBaseline == null`.
            val foodAnswer = foodRead?.getOrNull()
            val foodBaseline = foodProjection.adopt(foodAnswer, !captureRead.ready || queuedFoodEntries(unconfirmed.filter { it.mayBeIn(foodAnswer) }, fid, member).isNotEmpty(), foodRead?.isFailure == true)
            val dayWater = com.dossiermd.data.offline.projectHydration(waterBaseline.orEmpty(), waterProjection.update(doseCaptures, waterBaseline.orEmpty().map { it.id }.toSet()), fid, member, today.toString(), todayWaterWindow)
            val daySleep = com.dossiermd.data.offline.projectSleep(sleepBaseline.orEmpty(), sleepProjection.update(doseCaptures, sleepBaseline.orEmpty().map { it.id }.toSet()), fid, member)
            val pendingFood = foodProjection.waiting(doseCaptures).filter { it.failureStatus == null }
            val dayFood = foodBaseline?.rows.orEmpty() + queuedFoodEntries(pendingFood, fid, member).map(::queuedFoodEntry)
            // A saved meal still waiting is not in the figure: the phone does not hold its nutrients.
            val foodPending = dayFood.size > foodBaseline?.rows.orEmpty().size ||
                queuedMealPresetLogs(pendingFood.filter { it.willReplay || it.confirmedId != null }, fid, member).any { it.body.logged_on == today.toString() }
            // Without the saved diary the figure holds waiting food only, so no waiting food today is no figure.
            val foodKnown = foodBaseline != null || dayFood.any { it.logged_on == today.toString() }
            fun pendingTile(tile: DayTile?, rowsPending: Boolean, baselineKnown: Boolean): DayTile? =
                tile?.let { if (rowsPending) it.copy(note = it.note + if (baselineKnown) " · Pending" else " · Pending; saved history unavailable") else it }
            // The day so far, in the spec's tile order. Derived once per answer, not on
            // each of Today's read landings: the steps tile alone parses every reading's timestamp.
            val tiles = remember(selectedId, selected?.sleep_target_min, today, zone, daySleep, stepsRead, stepsWindowSummary, stepsTodaySummary, dayWater, goalRead, dayFood, foodPending, foodKnown, foodBaseline != null, glucoseRead, exerciseRead) {
                selectedId?.let { id ->
                    listOfNotNull(
                        pendingTile(sleepTile(daySleep, today, id, sleepTargetMin(selected)), daySleep.any { it.id.startsWith("pending:") }, sleepBaseline != null),
                        stepsRead?.getOrNull()?.let { stepsTile(it, today, zone, id,
                            stepsWindowSummary?.getOrNull() ?: SummaryState.Unavailable(),
                            stepsTodaySummary?.getOrNull() ?: SummaryState.Unavailable()) },
                        pendingTile(waterTile(dayWater, goalRead?.getOrNull(), today, zone, id), dayWater.any { it.id.startsWith("pending:") }, waterBaseline != null),
                        pendingTile(if (foodKnown) foodTile(dayFood, goalRead?.getOrNull(), today, id) else null, foodPending, foodBaseline != null),
                        glucoseRead?.getOrNull()?.let { readings ->
                            val latest = readings.filter { it.metric_type == "blood_glucose" }
                                .maxByOrNull { measurementInstant(it.measured_at) ?: java.time.Instant.MIN }
                            glucoseTile(latest?.value, latest?.unit, latest?.measured_at, today, zone, id)
                        },
                        exerciseRead?.getOrNull()?.let { exerciseTile(it, today, id) },
                    )
                }.orEmpty()
            }
            // Offline, a failed read is one of two facts. Sleep and the measurement tiles can be
            // answered from the saved copy on this device: one that BEGAN there and ran out of time
            // (an InterruptedIOException — boundedRead's deadline) was still opening it and needed no
            // connection. Anything else — nothing saved, a read only the server can answer, or one
            // that began on the network (the same exception is a network timeout) — needs it.
            val savedCopyReads = mapOf("sleep" to sleepRead, "steps" to stepsRead, "water" to waterRead, "glucose" to glucoseRead, "food" to foodRead)
            val serverOnlyReads = listOf(goalRead, exerciseRead)
            fun stillOpening(tag: String, read: Result<*>?) =
                read?.exceptionOrNull() is java.io.InterruptedIOException && fromSavedCopy[tag] == true
            val dayReads = savedCopyReads.values + serverOnlyReads
            val dayFailed = dayReads.any { it?.isFailure == true }
            if (shown.shows(TodayCard.DAY_SO_FAR, tiles.isNotEmpty() || dayFailed)) {
                TodayDaySoFar(
                    tiles = tiles,
                    failed = dayFailed,
                    stillOpening = savedCopyReads.any { (tag, read) -> stillOpening(tag, read) },
                    needsConnection = serverOnlyReads.any { it?.isFailure == true } ||
                        savedCopyReads.any { (tag, read) -> read?.isFailure == true && !stillOpening(tag, read) },
                    settled = dayReads.all { it != null },
                    offline = offline,
                    columns = if (largeText) 1 else 2,
                    onOpen = onOpen,
                    onRetry = { dayRetry++ },
                )
            }

            // Life stages: one card per active stage. The cycle card needs ALL THREE of its
            // reads, which feed the one derivation Cycle and Trends use (cycleOptionsFor): a pregnancy
            // pauses its predictions, one that ended with no period since makes them postpartum, and
            // the preference says whether ovulation is suppressed. None of them is read as "no" from a
            // failure — that is a "Fertile window" told to someone on the pill — so a failure is said
            // below, and a pending read waits.
            val logsAndPregnancies = zipKnown(cycleLogs.readFact(), pregnancies.readFact()) { logs, preg -> logs to preg }
            val cycle = when (val basis = zipKnown(logsAndPregnancies, cyclePreference.readFact()) { both, pref -> both to pref }) {
                is ReadFact.Known -> {
                    val (both, pref) = basis.value
                    both.first?.takeIf { cycleOn && it.isNotEmpty() }?.let { logs -> Triple(logs, both.second.orEmpty(), pref) }
                }
                else -> null
            }
            val pregnancyInfo = if (pregnancyOn) pregnancies?.getOrNull()?.let { pregnancyCard(it, today) } else null
            val newbornInfo = newbornLogs?.getOrNull()?.let { newbornCard(it, nowMillis(), today, zone) }
            // The preference steers the cycle card alone: with no cycle logs there is no card for it
            // to steer, so a failed preference read fails nothing.
            val preferenceNeeded = cycleLogs?.getOrNull()?.isNotEmpty() == true
            val lifeReads = listOf(cycleLogs, pregnancies, newbornLogs) + if (preferenceNeeded) listOf(cyclePreference) else emptyList()
            val lifeFailed = lifeReads.any { it?.isFailure == true }
            // Cycle is on but this person's history read back EMPTY: offer a way in rather than
            // nothing — Trends → Life stages → Cycle was otherwise the only path (2026-10-09). A
            // failed or pending read is not "empty"; the failure line below covers that.
            // Nor is it offered for a man, unless Life stages is pinned.
            val cycleWayIn = cycleOn && selectedId != null && cycleLogs?.getOrNull()?.isEmpty() == true &&
                (selected?.sex != "male" || shown.isPinned(TodayCard.LIFE_STAGE))
            val anyStage = cycle != null || pregnancyInfo != null || newbornInfo != null || cycleWayIn
            val lifeStagesShown = shown.shows(TodayCard.LIFE_STAGE, anyStage || lifeFailed)
            if (lifeStagesShown) {
                cycle?.let { (logs, cyclePregnancies, pref) ->
                    PersonCycleCard(
                        logs,
                        onOpen = { onOpen("cycle/$selectedId") },
                        pregnancies = cyclePregnancies,
                        pref = pref,
                        today = today.toString(),
                    )
                }
                pregnancyInfo?.let { card ->
                    SectionCard("Pregnancy", onClick = { onOpen("pregnancy/$selectedId") }) {
                        Text(card.title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                        if (card.body.isNotBlank()) MutedText(card.body)
                    }
                }
                newbornInfo?.let { card ->
                    SectionCard("Newborn", onClick = { onOpen(Dest.Newborn.route) }) {
                        Text(card.title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                        MutedText(card.body)
                    }
                }
                // A stage whose read failed may be active: say so rather than leave it out silently.
                if (lifeFailed || !anyStage) {
                    SectionCard("Life stages") {
                        when {
                            lifeFailed -> SectionReadError("Life-stage cards couldn't be loaded.", onRetry = { lifeRetry++ })
                            lifeReads.all { it != null } -> MutedText("No cycle, pregnancy or newborn being tracked")
                            else -> MutedText("Loading…")
                        }
                    }
                }
            }

            // Coming up.
            val upcoming = selectedId?.let { id -> events?.getOrNull()?.let { comingUp(it, id, today) } }
            if (shown.shows(TodayCard.COMING_UP, events?.isFailure == true || !upcoming.isNullOrEmpty())) {
                TodayComingUp(
                    read = events,
                    upcoming = upcoming.orEmpty(),
                    onOpenCalendar = { onOpen(selectedId?.let { "calendar/$it" } ?: Dest.Calendar.route) },
                    onRetry = { eventsRetry++ },
                )
            }

            // The Cycle way in belongs to Life stages (hiding that card hides it) but is drawn
            // last: an invitation for someone with nothing logged must not push the day's real
            // content — Coming up — below the fold. The add sheet's own target, so a tap opens
            // THIS person's day editor exactly as "＋ → Cycle day" does; Quick log's rule applies
            // (only a local person is written into), so a viewer or linked person just opens Cycle.
            if (lifeStagesShown && cycleWayIn) {
                val logDay = localPersonId?.let { id ->
                    quickAddTargets(session, id, rosterResolved).firstOrNull { it.key == "cycle" }
                }
                SectionCard(
                    "Cycle",
                    onClick = {
                        if (logDay != null) onQuickLog(logDay, localPersonId) else onOpen("cycle/$selectedId")
                    },
                ) {
                    Text(
                        if (logDay != null) "Log a cycle day" else "Open Cycle",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    MutedText("Nothing logged yet · periods, symptoms, intimacy")
                }
            }

            Row(verticalAlignment = Alignment.CenterVertically) {
                TextButton(onClick = { editOpen = true }) { Text("Edit Today") }
                MutedText("Pin or hide cards")
            }
            if (editOpen) {
                EditTodaySheet(
                    prefs = shown,
                    candidates = candidates,
                    // Until the favourites have been read, this person's pinned-metric choices are
                    // not known to be gone, so they still count as theirs.
                    pinnedKnown = ranges?.isSuccess == true,
                    whose = firstName?.let { "$it tracks" } ?: "you track",
                    canLog = editable,
                    onChange = { savePrefs(it) },
                    onDismiss = { editOpen = false },
                )
            }
        }
        }
    }
    }
}

/** Offline, a day tile whose saved copy did not open before its read's deadline. The copy is on the
 *  device, so "needs a connection" would be false: it has no answer YET, which is not the same claim
 *  as "nothing is saved" (Home's wording, kept when Today replaced it). */
internal const val SAVED_READINGS_STILL_OPENING = "Your saved readings are still opening. Try again in a moment."

/** A session-store read that cannot take Today down: a store that fails to read is the default. */
private suspend fun readSessionPref(read: suspend () -> String?): String? =
    try {
        read()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        null
    }

/** One day-so-far read: null for a feature that is off (no tile, and not a failure), else the read
 *  under the summary pool Trends shares. [fromSavedCopy] hears whether it begins on the device's
 *  saved copy — [OfflineState.shortCircuit], the rule `OfflineFallbackApi` decides by — as it
 *  starts (a deadline may run out while it waits for the pool) and again as it reaches the API. */
private suspend fun <T> dayRead(
    enabled: Boolean,
    memberId: String?,
    fromSavedCopy: ((Boolean) -> Unit)? = null,
    read: suspend (String) -> T,
): T? {
    if (!enabled || memberId == null) return null
    fromSavedCopy?.invoke(OfflineState.shortCircuit)
    return trendSummaryPermits.withPermit {
        fromSavedCopy?.invoke(OfflineState.shortCircuit)
        read(memberId)
    }
}

/** The selected person's pinned metrics, as series keys ([seriesKey], the one rule). */
private fun pinnedMetricKeys(ranges: List<MetricRangeOut>, memberId: String?): List<String> =
    ranges.filter { it.favorite && it.member_id == memberId }.map { seriesKey(it.metric_type, it.custom_metric) }

/** "N of M taken" — the regimen header's count (RegimenContent), each regimen capped at what its
 *  schedule owes on [day] ([dueTargetOn]: nothing on a day it skips). */
internal fun dosesTakenLine(regimens: List<SupplementOut>, intakes: List<SupplementIntakeOut>, day: LocalDate): String? {
    val live = regimens.filter { it.active && !it.course_complete }
    val due = live.associate { it.id to (dueTargetOn(it, day) ?: 0) }
    val expected = due.values.sum()
    if (expected == 0) return null
    val taken = live.sumOf { minOf(dosesOnScheduleDay(it, intakes, day).count { dose -> dose.isTaken }, due[it.id] ?: 0) }
    return "$taken of $expected taken"
}

/**
 * [whose] is the first name of the person whose doses these are when that is not the signed-in
 * person, and goes in the title: a caregiver ticking a ring must be able to see whose dose it is.
 */
@Composable
private fun TodayDueNow(
    whose: String?,
    supplementsRead: Result<List<SupplementOut>>?,
    treatmentsRead: Result<List<TreatmentCycleOut>>?,
    rows: List<RegimenDoseRow>,
    takenLine: String?,
    treatmentDay: String?,
    /** [runningLowRows] of the shown regimens: each opens its item. */
    runningLow: List<Pair<SupplementOut, String>>,
    message: String?,
    rowEnabled: (String) -> Boolean,
    onLog: (SupplementOut) -> Unit,
    /** A row was tapped, away from its circle. */
    onOpenRow: (RegimenDoseRow) -> Unit,
    onOpenRegimen: (SupplementOut) -> Unit,
    onOpenTreatments: () -> Unit,
    onRetry: () -> Unit,
) {
    SectionCard(
        whose?.let { "Due now · $it" } ?: "Due now",
        action = takenLine?.let { line ->
            { Text(line, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        },
    ) {
        when {
            supplementsRead == null -> MutedText("Loading…")
            supplementsRead.isFailure -> SectionReadError("Today's doses couldn't be loaded.", onRetry)
            else -> rows.forEach { row ->
                RegimenChecklistRow(
                    row = row,
                    enabled = rowEnabled(row.regimen.id),
                    compact = false,
                    selected = null,
                    onLog = { onLog(row.regimen) },
                    onOpen = { onOpenRow(row) },
                )
            }
        }
        treatmentDay?.let { RowItem(it, "Open treatments", onClick = onOpenTreatments, showDivider = false) }
        // Only reads that ANSWERED — both of them — may say there is nothing to take. A failed
        // treatment read adds nothing to a card with doses on it, but today may be a treatment day.
        if (supplementsRead?.isSuccess == true && rows.isEmpty() && treatmentDay == null) {
            when {
                treatmentsRead == null -> MutedText("Loading…")
                treatmentsRead.isFailure -> SectionReadError("Treatment days couldn't be checked.", onRetry)
                else -> MutedText("Nothing due today")
            }
        }
        if (supplementsRead?.isSuccess == true) RunningLowList(runningLow, onOpenRegimen)
        message?.let { MutedText(it) }
    }
}

@Composable
private fun TodayQuickLog(
    tiles: List<AddTarget>?,
    caption: String,
    columns: Int,
    favouritesFailed: Boolean,
    onPick: (AddTarget) -> Unit,
    onChoose: () -> Unit,
    onRetry: () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            SectionLabel("Quick log")
            Text(caption, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        when {
            tiles == null -> MutedText("Loading…")
            // Chosen mode, nothing on offer — and the pinned metrics that may be the choices could not
            // be read, so this is not "nothing chosen" and must not read as an instruction to choose.
            tiles.isEmpty() && favouritesFailed -> SectionReadError("Your pinned metrics couldn't be loaded.", onRetry)
            // Chosen mode with none of the choices on offer for this person.
            tiles.isEmpty() -> TextButton(onClick = onChoose) { Text("Choose up to four in Edit Today") }
            else -> tiles.chunked(columns).forEach { line ->
                Row(Modifier.height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    line.forEach { target ->
                        QuickLogTile(target, Modifier.weight(1f).fillMaxHeight()) { onPick(target) }
                    }
                    repeat(columns - line.size) { Spacer(Modifier.weight(1f)) }
                }
            }
        }
    }
}

/** A Quick log tile IS an add-sheet target: tapping it is exactly the sheet's pick. */
@Composable
private fun QuickLogTile(target: AddTarget, modifier: Modifier, onClick: () -> Unit) {
    // A tile that logs into a tracker takes that tracker's tone, so the two tabs colour it alike; a
    // reading is a metric, not a tracker, and stays teal. The glyph is the tile's own (quickLogIcon).
    val tracker = quickLogTracker(target.key)
    val icon = quickLogIcon(target.key, tracker)
    val tone = tracker?.let(::trackerIconTone) ?: Tone.TEAL
    Surface(
        onClick = onClick,
        modifier = modifier.heightIn(min = 72.dp).semantics { contentDescription = "Log ${target.label}" },
        shape = CardShape,
        color = MaterialTheme.colorScheme.surface,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Column(
            Modifier.padding(horizontal = 4.dp, vertical = 10.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(7.dp, Alignment.CenterVertically),
        ) {
            Box(
                Modifier.size(Space.iconTile).clip(ControlShape).background(toneTint(tone)),
                contentAlignment = Alignment.Center,
            ) {
                Icon(icon, contentDescription = null, tint = toneColor(tone), modifier = Modifier.size(Space.iconGlyph))
            }
            // The tile's own description ("Log Weight") is what is announced; the label is its picture.
            Text(
                target.label,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.SemiBold,
                textAlign = TextAlign.Center,
                modifier = Modifier.clearAndSetSemantics {},
            )
        }
    }
}

/** The tracker's own glyph, except where two tiles would share one (Medication, Dose and Supplement;
 *  Weight and Reading). Those take a glyph that no destination uses. */
internal fun quickLogIcon(key: String, tracker: TrendTracker? = quickLogTracker(key)) = when (key) {
    "dose" -> Icons.Outlined.CheckCircle
    "supplement" -> Icons.Outlined.Spa
    "reading:weight" -> Icons.Outlined.MonitorWeight
    else -> tracker?.dest?.icon ?: Dest.Measurements.icon
}

/** The Trends tracker an add-sheet key logs into, or null for a reading (a metric, not a tracker). */
private fun quickLogTracker(key: String): TrendTracker? = when (key) {
    "dose", "medication", "supplement" -> TrendTracker.REGIMEN
    "food" -> TrendTracker.NUTRITION
    "workout" -> TrendTracker.EXERCISE
    "sleep" -> TrendTracker.SLEEP
    "cycle" -> TrendTracker.CYCLE
    else -> null
}

@Composable
private fun TodayDaySoFar(
    tiles: List<DayTile>,
    failed: Boolean,
    stillOpening: Boolean,
    needsConnection: Boolean,
    settled: Boolean,
    offline: Boolean,
    columns: Int,
    onOpen: (String) -> Unit,
    onRetry: () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SectionLabel("The day so far")
        tiles.chunked(columns).forEach { line ->
            Row(horizontalArrangement = Arrangement.spacedBy(Space.cardGap)) {
                line.forEach { tile -> Box(Modifier.weight(1f)) { DayTileCard(tile) { onOpen(tile.route) } } }
                repeat(columns - line.size) { Spacer(Modifier.weight(1f)) }
            }
        }
        // A failed tile is left out, never drawn as a zero; a line says why for the card. Offline
        // that is one line per reason, since the two need different things from the person.
        when {
            failed && offline -> {
                if (stillOpening) MutedText(SAVED_READINGS_STILL_OPENING)
                if (needsConnection) MutedText("Some figures need a connection")
            }
            failed -> SectionReadError("Some figures couldn't be loaded.", onRetry)
            tiles.isEmpty() && settled -> MutedText("No figures logged in the last 14 days")
            tiles.isEmpty() -> MutedText("Loading…")
        }
    }
}

@Composable
private fun DayTileCard(tile: DayTile, onClick: () -> Unit) {
    SectionCard(onClick = onClick) {
        Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Text(tile.label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            ValueUnit(tile.value, tile.unit, valueStyle = MaterialTheme.typography.titleLarge)
            tile.progress?.let { fraction ->
                LinearProgressIndicator(
                    progress = { fraction },
                    modifier = Modifier.fillMaxWidth().padding(top = 3.dp),
                    color = toneColor(tile.progressTone),
                    trackColor = MaterialTheme.colorScheme.surfaceVariant,
                    gapSize = 0.dp,
                    drawStopIndicator = {},
                )
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                tile.dotTone?.let { dot -> Box(Modifier.size(8.dp).clip(CircleShape).background(toneColor(dot))) }
                Text(tile.note, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun TodayComingUp(
    read: Result<List<EventOut>>?,
    upcoming: List<EventOut>,
    onOpenCalendar: () -> Unit,
    onRetry: () -> Unit,
) {
    SectionCard("Coming up", action = { TextButton(onClick = onOpenCalendar) { Text("Calendar") } }) {
        RegimenDisplayFeedback(read?.isSuccess == true && upcoming.any { it.supplement_id != null })
        when {
            read == null -> MutedText("Loading…")
            read.isFailure -> SectionReadError("Your calendar couldn't be loaded.", onRetry)
            upcoming.isEmpty() -> MutedText("Nothing scheduled")
            else -> upcoming.forEachIndexed { index, event ->
                val time = eventTimeLabel(event)
                RowItem(
                    LocalRegimenEventDisplay.current(event).title,
                    listOfNotNull(if (LocalRegimenEventDisplay.current(event).keptPrivate) "Kept private" else null, fmtShortDate(event.scheduled_for), time).joinToString(" · "),
                    showDivider = index < upcoming.lastIndex,
                )
            }
        }
    }
}

/**
 * Edit Today: hide or pin each card, and choose between learned and
 * hand-picked quick logs. Every change is saved as it is made; Done only closes.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun EditTodaySheet(
    prefs: TodayPrefs,
    candidates: List<AddTarget>,
    pinnedKnown: Boolean,
    whose: String,
    canLog: Boolean,
    onChange: (TodayPrefs) -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        shape = SheetShape,
        containerColor = MaterialTheme.colorScheme.surface,
    ) {
        Column(
            Modifier.verticalScroll(rememberScrollState())
                .padding(start = Space.gutter, end = Space.gutter, bottom = Space.gutter),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            SheetHeader(
                "Edit Today",
                "Today fills itself from what $whose. Hide a card you never use, or pin one so it always shows.",
            )
            // A viewer is never offered Quick log, so there is nothing of it to arrange.
            TodayCard.entries.filter { canLog || it != TodayCard.QUICK_LOG }.forEach { card ->
                EditTodayRow(card, prefs, onChange)
            }
            if (canLog) {
                SectionLabel("Quick-log buttons")
                SegmentedControl(
                    listOf(QUICK_MODE_LEARNED to "Learned for you", QUICK_MODE_CHOSEN to "Choose myself"),
                    prefs.quickMode,
                    { onChange(prefs.withQuickMode(it)) },
                )
                if (prefs.quickMode == QUICK_MODE_CHOSEN) {
                    // A pinned-metric tile is offered only once the favourites read has answered;
                    // until then a chosen `reading:*` key may well be this person's own, so it counts
                    // as offered and is never released to make room.
                    val unconfirmedPins = if (pinnedKnown) emptyList() else prefs.quickChosen.filter { it.startsWith("reading:") }
                    val offered = candidates.map { it.key }.toSet() + unconfirmedPins
                    // The cap counts what THIS person is offered: a key chosen on someone else's Today
                    // must not take one of their four slots.
                    val chosenHere = prefs.quickChosen.count { it in offered }
                    candidates.forEach { target ->
                        val chosen = target.key in prefs.quickChosen
                        val allowed = chosen || chosenHere < QUICK_LOG_LIMIT
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = 48.dp).toggleable(
                                value = chosen,
                                enabled = allowed,
                                role = Role.Checkbox,
                                onValueChange = { onChange(toggleQuickChoice(prefs, target.key, offered)) },
                            ),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Checkbox(checked = chosen, onCheckedChange = null, enabled = allowed)
                            Text(target.label, style = MaterialTheme.typography.bodyMedium)
                        }
                    }
                }
            }
            Button(onClick = onDismiss, modifier = Modifier.fillMaxWidth()) { Text("Done") }
        }
    }
}

/**
 * Check or uncheck one Quick log choice. Unchecking always works. The store keeps four choices in all
 * ([TodayPrefs.decode] caps it), so checking one this person is offered first gives up as many choices
 * this person is NOT offered as it needs, oldest first — never one of theirs.
 */
private fun toggleQuickChoice(prefs: TodayPrefs, key: String, offered: Set<String>): TodayPrefs {
    if (key in prefs.quickChosen) return prefs.toggleChosen(key)
    val overflow = prefs.quickChosen.size + 1 - QUICK_LOG_LIMIT
    val released = prefs.quickChosen.filter { it !in offered }.take(overflow.coerceAtLeast(0)).toSet()
    return prefs.copy(quickChosen = prefs.quickChosen - released).toggleChosen(key)
}

@Composable
private fun EditTodayRow(card: TodayCard, prefs: TodayPrefs, onChange: (TodayPrefs) -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text(card.label, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            MutedText(card.description)
        }
        if (card.pinnable) {
            val pinned = prefs.isPinned(card)
            IconToggleButton(
                checked = pinned,
                onCheckedChange = { onChange(prefs.togglePinned(card)) },
                // A hidden card cannot show, so pinning it would promise something it will not do.
                enabled = !prefs.isHidden(card),
                modifier = Modifier.size(Space.hitTarget),
            ) {
                Icon(
                    if (pinned) Icons.Filled.PushPin else Icons.Outlined.PushPin,
                    contentDescription = "Pin ${card.label}",
                    tint = if (pinned) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        Switch(
            checked = !prefs.isHidden(card),
            onCheckedChange = { onChange(prefs.toggleHidden(card)) },
            modifier = Modifier.semantics { contentDescription = "Show ${card.label}" },
        )
    }
}
