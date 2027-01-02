package com.dossiermd.ui

import com.dossiermd.data.episodeHistory
import com.dossiermd.data.labPanelHistory
import com.dossiermd.data.CollectedHistory
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Favorite
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.FlagResolution
import com.dossiermd.data.HubSummaryOut
import com.dossiermd.data.RecordOut
import com.dossiermd.data.Session
import com.dossiermd.data.toUpdateBody
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Space
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

/** One dated item on a person's combined medical-history timeline. */
// [date] orders and groups the timeline: an ISO day, a bare "YYYY" for a year-only record (it sorts
// after that year's days) or "" for "Date unknown" (its own last group). [dateLabel] overrides the
// rendered day so a year is never drawn as a made-up day.
private data class HistoryItem(
    val date: String,
    val title: String,
    val kind: String,
    val dateLabel: String? = null,
    /** What a tap opens; null for an entry that has its own page elsewhere. */
    val opens: MedicalHistorySelection? = null,
)

private data class MedicalHistoryUiOwner(
    val repository: DossierMDRepository,
    val accountId: String,
    val familyId: String,
    val personId: String?,
    val role: String,
    val editable: Boolean,
    val episodesEnabled: Boolean,
)

private sealed interface MedicalHistorySelection {
    val id: String
    val savedKey: String

    data class Record(override val id: String) : MedicalHistorySelection {
        override val savedKey = "record:$id"
    }

    data class Episode(override val id: String) : MedicalHistorySelection {
        override val savedKey = "episode:$id"
    }

    companion object {
        fun restore(savedKey: String?): MedicalHistorySelection? = when {
            savedKey?.startsWith("record:") == true -> Record(savedKey.substringAfter("record:"))
            savedKey?.startsWith("episode:") == true -> Episode(savedKey.substringAfter("episode:"))
            else -> null
        }
    }
}

private class MedicalHistoryOwnerLease {
    @Volatile var active = true
}

private suspend fun <T> medicalHistoryOwnedRequest(
    onAuthorizationError: (Throwable) -> Boolean,
    request: suspend () -> T,
): T = try {
    request().also { currentCoroutineContext().ensureActive() }
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    // A transport may finish in NonCancellable; a disposed owner must publish nothing.
    currentCoroutineContext().ensureActive()
    onAuthorizationError(error)
    throw error
}

/** The "when" descriptor for a problem-list row: an open condition reads "since <start>",
 *  a closed one a "<start> → <end>" range. "~" marks a best-guess date.
 *  TWIN: web `MedicalHistoryPage.tsx` `conditionWhen`. */
private fun conditionWhen(r: RecordOut): String {
    val start = recordStartLabel(r)
    val end = r.ended_on?.takeIf { it.isNotBlank() }?.let { fmtDate(it) }.orEmpty()
    return when {
        start.isNotBlank() && end.isNotBlank() -> "$start → $end"
        end.isNotBlank() -> end
        start.isNotBlank() -> "Since $start"
        else -> ""
    }
}

/** The canonical start label (ui/Records.kt), or "" when the date is unknown. */
private fun recordStartLabel(r: RecordOut): String =
    if (recordDateGroup(r) == RecordDateGroup.Unknown) "" else recordDateLabel(r)

/**
 * Medical history: the conditions and allergies in full, then one timeline of everything dated
 * (records, episodes, calendar events, lab panels and immunisations), newest first.
 */
@Composable
fun MedicalHistoryScreen(
    vm: MainViewModel,
    session: Session,
    preselectMemberId: String? = null,
    /** Opens the per-diagnosis dashboard for a condition, as the web record detail does. */
    onOpenConditionHub: (String) -> Unit = {},
    onOpenAllergies: (String) -> Unit = {},
    onOpenDocument: (String) -> Unit = {},
    onOpenCollection: (String) -> Unit = {},
) {
    val repo = vm.repo
    val owner = MedicalHistoryUiOwner(
        repository = repo,
        accountId = session.me.id,
        familyId = session.activeFamilyId,
        personId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId,
        role = session.role,
        editable = canEdit(session),
        episodesEnabled = session.flag("episodes"),
    )
    key(owner) {
        MedicalHistoryAuthorizationOwner(vm, session, owner, onOpenConditionHub, onOpenAllergies, onOpenDocument, onOpenCollection)
    }
}

@Composable
private fun MedicalHistoryAuthorizationOwner(
    vm: MainViewModel,
    session: Session,
    owner: MedicalHistoryUiOwner,
    onOpenConditionHub: (String) -> Unit,
    onOpenAllergies: (String) -> Unit,
    onOpenDocument: (String) -> Unit,
    onOpenCollection: (String) -> Unit,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            "Medical history",
        ) {
            ListReadError(
                title = "Could not load medical history",
                description = "Access to this medical history was rejected. Retry before showing protected health data again.",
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
        val lease = remember { MedicalHistoryOwnerLease() }
        DisposableEffect(lease) {
            onDispose { lease.active = false }
        }
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            val rejected = OfflinePolicy.isSessionRejected(error)
            if (
                rejected &&
                lease.active &&
                claimedGeneration == authorizationGeneration
            ) {
                lease.active = false
                authorizationFailure = error to System.currentTimeMillis()
            }
            rejected
        }
        MedicalHistoryContent(
            vm = vm,
            session = session,
            owner = owner,
            authorizationGeneration = claimedGeneration,
            onAuthorizationError = rejectIfUnauthorized,
            onOpenConditionHub = onOpenConditionHub,
            onOpenAllergies = onOpenAllergies,
            onOpenDocument = onOpenDocument,
            onOpenCollection = onOpenCollection,
        )
    }
}

@Composable
private fun MedicalHistoryContent(
    vm: MainViewModel,
    session: Session,
    owner: MedicalHistoryUiOwner,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    onOpenConditionHub: (String) -> Unit,
    onOpenAllergies: (String) -> Unit,
    onOpenDocument: (String) -> Unit,
    onOpenCollection: (String) -> Unit,
) {
    val repo = owner.repository
    val fid = owner.familyId
    val editable = owner.editable
    val readOwner = listOf(
        repo,
        owner.accountId,
        fid,
        owner.personId,
        owner.role,
        editable,
        owner.episodesEnabled,
        authorizationGeneration,
    )
    val membersState = featureScopedRead(session, emptyList(),
        identity = listOf(readOwner, "medical-history-members"),
        refresh = Unit,
    ) {
        medicalHistoryOwnedRequest(onAuthorizationError) {
            repo.api.members(fid)
        }
    }
    val members = membersState.data.orEmpty()
    val memberId = owner.personId ?: members.firstOrNull()?.id
    var addOpen by remember(memberId) { mutableStateOf(false) }
    // Which card's Add was pressed: null is the timeline's, for any record. Kept after the form
    // closes, so a save being retried keeps its form.
    var addType by remember(memberId) { mutableStateOf<String?>(null) }
    // The record being edited from its detail — the same sheet the person page uses, so a
    // diagnosis is edited and deleted where it is read (web RecordDetailDialog's Edit/Delete).
    var editRecord by remember(memberId) { mutableStateOf<RecordOut?>(null) }
    var editEpisode by remember(memberId) { mutableStateOf<EpisodeOut?>(null) }
    var refresh by remember(memberId) { mutableStateOf(0) }

    // Preferred coding vocabulary for the record dialog's coded-concept autocomplete.
    val usageState = featureScopedRead(session, emptyList(),
        identity = listOf(readOwner, "medical-history-usage"),
        refresh = Unit,
    ) {
        medicalHistoryOwnedRequest(onAuthorizationError) {
            repo.api.usage(fid)
        }
    }
    val preferred = usageState.data?.preferred_taxonomy ?: "none"

    val recordsState = featureScopedRead(session, emptyList(),
        identity = listOf(readOwner, memberId, "medical-history-records"),
        refresh = refresh,
    ) {
        if (memberId == null) {
            RecordsRead(emptyList(), complete = true)
        } else {
            medicalHistoryOwnedRequest(onAuthorizationError) {
                readRecordsOrSaved(repo.api, fid, memberId)
            }
        }
    }
    val eventsState = featureScopedRead(session, emptyList(),
        identity = listOf(readOwner, memberId, "medical-history-events"),
        // The timeline's "Try again" must re-read this source too.
        refresh = refresh,
    ) {
        // A history timeline shows past appointments/tests going back years, so it needs an
        // explicit far-past start — events otherwise default to only the last 366 days of past.
        if (memberId == null) {
            emptyList()
        } else {
            medicalHistoryOwnedRequest(onAuthorizationError) {
                repo.api.events(fid, memberId, start = "1900-01-01")
            }
        }
    }
    val labsState = featureScopedRead(session, listOf("labs"),
        identity = listOf(readOwner, memberId, "medical-history-labs"),
        // The timeline's "Try again" must re-read this source too.
        refresh = refresh,
    ) {
        if (memberId == null) {
            CollectedHistory(emptyList(), complete = true, nextCursor = null)
        } else {
            medicalHistoryOwnedRequest(onAuthorizationError) {
                repo.api.labPanelHistory(fid, memberId)
            }
        }
    }
    // Every page read so far, plus "Load more".
    val labHistory = rememberHistoryContinuation(labsState.data, { it.id }) { cursor ->
        medicalHistoryOwnedRequest(onAuthorizationError) { repo.api.labPanelHistory(fid, memberId.orEmpty(), cursor = cursor) }
    }
    val immsState = featureScopedRead(session, emptyList(),
        identity = listOf(readOwner, memberId, "medical-history-immunizations"),
        // The timeline's "Try again" must re-read this source too.
        refresh = refresh,
    ) {
        if (memberId == null) {
            emptyList()
        } else {
            medicalHistoryOwnedRequest(onAuthorizationError) {
                repo.immunizations(fid, memberId)
            }
        }
    }
    // The Episodes page is flag-gated, so its rows on the timeline are too — with the flag
    // off nothing is fetched and nothing is drawn.
    val episodesState = featureScopedRead(session, emptyList(),
        // Shares the records' refresh counter so the timeline's one "Try again" re-reads BOTH
        // halves of it — a retry that only re-read half would leave the error on screen.
        identity = listOf(readOwner, memberId, "medical-history-episodes"),
        refresh = refresh,
    ) {
        if (memberId == null || !owner.episodesEnabled) {
            CollectedHistory(emptyList(), complete = true, nextCursor = null)
        } else {
            medicalHistoryOwnedRequest(onAuthorizationError) {
                repo.api.episodeHistory(fid, memberId)
            }
        }
    }
    val episodeHistory = rememberHistoryContinuation(episodesState.data, { it.id }) { cursor ->
        medicalHistoryOwnedRequest(onAuthorizationError) { repo.api.episodeHistory(fid, memberId.orEmpty(), cursor = cursor) }
    }

    val records = recordsState.data?.rows.orEmpty().filter { it.member_id == memberId }
    val episodes = episodeHistory.items.orEmpty().filter { it.member_id == memberId }

    // Assembled before the list so the body is a single top-level LazyColumn (a decades-long
    // timeline renders only its visible rows). The read states above return emptyList when
    // memberId is null, so this is safe to compute unconditionally.
    val timeline = buildList {
        records.forEach { r ->
            add(HistoryItem(recordSortKey(r), r.title, recordKindLabel(r.record_type), recordDateLabel(r), MedicalHistorySelection.Record(r.id)))
        }
        eventsState.data.orEmpty().forEach { e ->
            // Recurring self-log nudges (supplement doses, measurement/sleep/cycle/check-in/
            // assessment reminders — e.g. "Take Vitamin C") are a living schedule, not medical
            // history — they belong in the Reminders tab, never the history timeline.
            if (e.scheduled_for.isNotBlank() && !isReminderEvent(e)) {
                val kind = recordKindLabel(e.event_type) + (if (e.status != "scheduled") " · ${recordKindLabel(e.status)}" else "")
                add(HistoryItem(e.scheduled_for, e.title.ifBlank { recordKindLabel(e.event_type) }, kind))
            }
        }
        labHistory.items.orEmpty().forEach { p ->
            if (p.collected_on.isNotBlank()) {
                add(HistoryItem(p.collected_on, p.panel_name.ifBlank { recordKindLabel(p.panel_type) }, "Lab panel"))
            }
        }
        immsState.data.orEmpty().forEach { im ->
            val title = vaccineName(im.vaccine_code) + (im.dose_number?.let { " · dose $it" } ?: "")
            val day = im.given_on.orEmpty()
            add(HistoryItem(day, title, "Immunisation", dateLabel = if (day.isBlank()) "Date unknown" else null))
        }
        episodes.forEach { e ->
            // A bounded bout — a week of flu, a migraine attack — is medical history too; a
            // week with only an episode logged used to leave the timeline blank.
            add(HistoryItem(episodeDay(e), episodeKindLabel(e.kind), "Episode, " + episodeDuration(e), opens = MedicalHistorySelection.Episode(e.id)))
        }
    }.sortedByDescending { it.date }

    val twoPane = isTwoPane()
    var showResolved by rememberSaveable(readOwner, memberId) { mutableStateOf(false) }
    var category by rememberSaveable(readOwner, memberId) { mutableStateOf("") }
    var selectedSavedKey by rememberSaveable(
        readOwner,
        memberId,
        refresh,
    ) { mutableStateOf<String?>(null) }
    val selection = MedicalHistorySelection.restore(selectedSavedKey)
    val selectedRecord = (selection as? MedicalHistorySelection.Record)?.let { selected ->
        records.firstOrNull { it.id == selected.id }
    }
    val selectedEpisode = (selection as? MedicalHistorySelection.Episode)?.let { selected ->
        episodes.firstOrNull { it.id == selected.id }
    }
    // Only what was picked decides: a failed episodes read never hides the conditions and allergies.
    val selectionFailed = when (selection) {
        null -> false
        is MedicalHistorySelection.Record -> recordsState.error != null
        is MedicalHistorySelection.Episode -> episodesState.error != null
    }
    LaunchedEffect(
        selectedSavedKey,
        recordsState.data,
        recordsState.error,
        episodesState.data,
        episodesState.error,
    ) {
        val disappeared = when (selection) {
            null -> false
            is MedicalHistorySelection.Record ->
                recordsState.data != null && selectedRecord == null
            is MedicalHistorySelection.Episode ->
                episodesState.data != null && selectedEpisode == null
        }
        if (selectionFailed || disappeared) {
            selectedSavedKey = null
        }
    }
    fun openAddRecord(type: String? = null) {
        selectedSavedKey = null
        addType = type
        addOpen = true
    }
    val hubs = if (memberId != null && session.flag("condition_hubs") && records.any { it.record_type == "condition" }) {
        key(fid, memberId) {
            load(listOf(fid, memberId, HubsRefresh.layout)) { repo.api.memberHubs(fid, memberId) }.value?.getOrNull()
        }.orEmpty()
    } else {
        emptyList()
    }
    val open: (MedicalHistorySelection) -> Unit = { selectedSavedKey = it.savedKey }
    val shownKey = selectedSavedKey.takeUnless { selectionFailed }

    // First-run setup is keyed on RECORDS being empty (not the whole timeline) and, when shown,
    // takes over the view (hiding the timeline) — parity with the web MedicalHistoryPage.
    //
    // `recordsState.data` is null on a failed read, so records alone are honest here. The
    // EPISODES read was not: a person whose records are genuinely empty but whose episodes
    // failed to load got the "Add a condition or diagnosis" wizard over the top of the failure,
    // and the wizard returns @LazyScreenColumn before the error branches below could say
    // so. The first run is offered only when nothing in the timeline is in doubt.
    val recEmpty = recordsState.data?.let { it.complete && it.rows.isEmpty() } == true
    val histFirstRun = memberId != null && recEmpty && episodesState.error == null &&
        onboardingActive(session, "records")

    val cards = memberId?.let { id ->
        medicalHistorySections(
            id, records,
            complete = recordsState.data?.complete == true,
            hubs = hubs,
            showResolved = showResolved,
            onToggleResolved = { showResolved = !showResolved },
            selectedKey = shownKey,
            selectionEnabled = twoPane,
            onRecord = { open(MedicalHistorySelection.Record(it.id)) },
            onOpenHub = onOpenConditionHub,
            onOpenAllergies = { onOpenAllergies(id) },
            onAdd = if (editable) ({ openAddRecord(it) }) else null,
        )
    }.orEmpty()

    val listPane: @Composable () -> Unit = {
        LazyScreenColumn(
            "Medical history",
            itemSpacing = 0.dp,
        ) {
            fun block(key: String, content: @Composable () -> Unit) =
                item(key = key) { Box(Modifier.padding(bottom = Space.cardGap)) { content() } }
            if (memberId == null) {
                item { MutedText("Add a person to start tracking.") }
            } else if (histFirstRun) {
                // Fresh + editable account with no records yet → the focused setup takes over.
                item {
                    PageSetup(
                        session = session,
                        pageKey = "records",
                        icon = Icons.Outlined.Favorite,
                        title = "Add a condition or diagnosis",
                        description = "Record conditions, procedures, visits and more — your medical timeline builds up here.",
                        primaryLabel = "Add a condition or diagnosis",
                        onPrimary = { openAddRecord() },
                        onSkip = { vm.markOnboarding("records", "skipped") },
                    )
                }
                // Nothing recorded yet can still be an allergy, which is not a diagnosis to set up.
                block("allergies") { Box(Modifier.padding(top = Space.cardGap)) { RecordListBody(cards.drop(1)) } }
            } else {
                if (recordsState.data?.complete == false) block("records-incomplete") { MutedText(EMERGENCY_INCOMPLETE) }
                when {
                    recordsState.error != null -> block("history-error") {
                        Column {
                            SectionReadError(
                                "Could not load medical history. Please try again.",
                                onRetry = { refresh++ },
                            )
                            // That page has its own read, so it may still answer.
                            CardLink("Open allergies page") { onOpenAllergies(memberId) }
                        }
                    }
                    recordsState.data == null && recordsState.loading -> block("history-loading") { SectionLoading() }
                    else -> block("history-summary") {
                        RecordListBody(cards)
                    }
                }
                // Events, lab results, immunisations and episodes feed only the timeline. A failed read is
                // not an empty history: name what didn't load (web PersonTimeline names each
                // failed category) and say "No dated history yet" only once every source landed.
                val timelineFailed = listOf(
                    "events" to eventsState,
                    "lab results" to labsState,
                    "immunisations" to immsState,
                    "episodes" to episodesState,
                ).filter { it.second.error != null && it.second.data == null }.map { it.first }
                if (timelineFailed.isNotEmpty()) {
                    block("timeline-read-error") {
                        SectionReadError(
                            "We can't tell you about this person's ${timelineFailed.joinToString(", ")} yet — this didn't load. Nothing has been lost.",
                            onRetry = { refresh++ },
                        )
                    }
                }
                // Only resolved-off/hidden labs leave the required sources; pending/error stays incomplete.
                // Twins: web PersonTimeline; iOS MedicalHistoryScreen.historySources.
                val labsExcluded = session.flagResolution == FlagResolution.RESOLVED && !session.flag("labs")
                val allSourcesLanded = recordsState.data?.complete == true && eventsState.data != null &&
                    (labsExcluded || labsState.data != null) && immsState.data != null && episodesState.data != null
                item(key = "timeline-label") {
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 48.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        SectionLabel("Timeline")
                        if (editable) AddAction("Add a record") { openAddRecord() }
                    }
                }
                val categories = timeline.map { historyCategory(it.kind).label }.distinct()
                    .sortedBy { HISTORY_CATEGORIES.indexOf(it) }
                val chosen = category.takeIf { it in categories }.orEmpty()
                if (categories.size > 1) item(key = "timeline-filter") {
                    ChipRow(listOf("" to "All") + categories.map { it to it }, chosen) { category = it }
                }
                if (timeline.isEmpty() && allSourcesLanded) {
                    block("timeline-empty") {
                        FirstRunCard(
                            title = "No dated history yet",
                            description = "Add records, events, lab panels or immunisations — your timeline fills in here.",
                        )
                    }
                }
                // Entries have no stable unique id, so they use positional keys.
                timeline.filter { chosen.isEmpty() || historyCategory(it.kind).label == chosen }
                    .groupBy { it.date.take(4) }.forEach { (year, yearItems) ->
                        item(key = "year-$year") {
                            Text(
                                year.ifEmpty { RecordCopy.YEAR_GROUP_UNKNOWN },
                                style = MaterialTheme.typography.headlineSmall,
                                modifier = Modifier.padding(top = 12.dp, bottom = 10.dp).semantics { heading() },
                            )
                        }
                        itemsIndexed(yearItems) { i, entry ->
                            TimelineEntry(
                                entry,
                                last = i == yearItems.lastIndex,
                                selected = entry.opens?.takeIf { twoPane }?.let { it.savedKey == shownKey },
                                onOpen = open,
                            )
                        }
                    }
                if (timeline.size in 1..3 && allSourcesLanded) item(key = "timeline-hint") {
                    MutedText("Visits, lab results, vaccines and procedures join this as you add them.")
                }
                if (!labHistory.complete || !episodeHistory.complete) {
                    item(key = "history-continuation") {
                        HistoryContinuation(labHistory)
                        HistoryContinuation(episodeHistory)
                    }
                }
            }
        }
    }

    val detailPane: @Composable (onBack: (() -> Unit)?) -> Unit = { onBack ->
        when {
            selectedRecord != null && !selectionFailed -> {
                key(MedicalHistorySelection.Record(selectedRecord.id).savedKey) {
                    ScreenColumn(
                        selectedRecord.title,
                        onBack = onBack,
                        // Delete lives inside the edit form, behind its confirmation.
                        trailing = { if (editable) EditAction { editRecord = selectedRecord } },
                    ) {
                        RecordFactsCard(selectedRecord, onAddNote = if (editable) ({ editRecord = selectedRecord }) else null)
                        hubForRecord(hubs, selectedRecord.id)?.takeUnless { it.hidden }?.let { hub ->
                            HubPageCard(hub, selectedRecord.title) { onOpenConditionHub(hub.id) }
                        }
                        RecordDocumentLinksPanel(repo, session, selectedRecord.id, onOpenDocument, onOpenCollection)
                    }
                }
            }
            selectedEpisode != null && !selectionFailed -> {
                key(MedicalHistorySelection.Episode(selectedEpisode.id).savedKey) {
                    ScreenColumn(
                        episodeKindLabel(selectedEpisode.kind),
                        onBack = onBack,
                        // One still waiting to sync has the queue's id, which the server doesn't know.
                        trailing = {
                            if (editable && !selectedEpisode.id.startsWith("queued:")) EditAction { editEpisode = selectedEpisode }
                        },
                    ) {
                        EpisodeFactsCard(selectedEpisode)
                    }
                }
            }
            else -> {
                CentredState {
                    Text(
                        "Select a medical-history item",
                        style = MaterialTheme.typography.headlineSmall,
                    )
                }
            }
        }
    }

    // A selected item at phone width is a PUSHED pane, not a modal — android/CLAUDE.md (UI conventions): any list
    // row opens a detail (pushed at phone width, a pane at 840dp). It used to be an AlertDialog
    // whose only action was "Close", which is why a record could be read but never edited.
    val panes = rememberSaveableStateHolder()
    val detailShown = !selectionFailed && (selectedRecord != null || selectedEpisode != null)
    if (twoPane) {
        ListDetailLayout(list = listPane, detail = { detailPane(null) })
    } else if (detailShown) {
        BackHandler(enabled = true) { selectedSavedKey = null }
        detailPane { selectedSavedKey = null }
    } else {
        // Keeps the place in the timeline while a detail covers it.
        panes.SaveableStateProvider("list") { listPane() }
    }

    val recordWrite = rememberCreateFormWrite(repo, fid,
        listOf("record-action", readOwner, authorizationGeneration))
    val recordCreateWrite = rememberCreateFormWrite(repo, fid,
        listOf(readOwner, authorizationGeneration),
    )
    if ((addOpen || recordCreateWrite.snapshot != null) && memberId != null) {
        // One Idempotency-Key per open form (rememberCreateKey): a retry replays, never duplicates.
        AddRecordDialog(
            open = addOpen,
            memberId = memberId,
            repo = repo,
            familyId = fid,
            preferredTaxonomy = preferred,
            memberName = members.find { it.id == memberId }?.display_name,
            defaultType = addType ?: "condition",
            allowedTypes = when (addType) {
                "condition" -> listOf("condition")
                "allergy" -> listOf("allergy", "intolerance")
                else -> GENERIC_RECORD_TYPES
            },
            onReadFailure = { failure -> onAuthorizationError(failure) },
            busy = recordCreateWrite.busy, error = recordCreateWrite.error,
            write = recordCreateWrite, onRetry = { recordCreateWrite.retry() },
            onDismiss = { if (!recordCreateWrite.busy) addOpen = false },
            onSave = { create ->
                recordCreateWrite.runKeyed(repo, fid, create.member_id, "records", create,
                    write = { frozen ->
                        medicalHistoryOwnedRequest(onAuthorizationError) {
                            repo.api.createRecord(frozen.owner.familyId, frozen.requestBody(), frozen.key)
                        }
                    },
                    onSuccess = {
                        addOpen = false
                        selectedSavedKey = null
                        refresh++
                        if (session.onboarding["records"] == null) {
                            vm.markOnboarding("records", "done")
                        }
                    },
                )
            },
            session = session,
        )
    }
    editEpisode?.let { target ->
        EditEpisode(repo, session, target, members.find { it.id == target.member_id }?.display_name ?: UNKNOWN_PERSON) { changed ->
            editEpisode = null
            if (changed) refresh++
        }
    }
    editRecord?.let { target ->
        AddRecordDialog(
            memberId = target.member_id,
            repo = repo,
            familyId = fid,
            preferredTaxonomy = preferred,
            onReadFailure = { failure -> onAuthorizationError(failure) },
            busy = recordWrite.busy, error = recordWrite.error,
            existing = target,
            memberName = members.find { it.id == target.member_id }?.display_name,
            onDismiss = { if (!recordWrite.busy) { editRecord = null; recordWrite.clear() } },
            onSave = { update ->
                recordWrite.run(
                    "Could not save this record. Your details are still here.",
                    write = {
                        medicalHistoryOwnedRequest(onAuthorizationError) {
                            repo.api.updateRecord(fid, target.id, update.toUpdateBody())
                        }
                    },
                    onSuccess = { editRecord = null; refresh++ },
                )
            },
            onDelete = {
                recordWrite.run(
                    "Could not delete this record. Try again.",
                    write = {
                        medicalHistoryOwnedRequest(onAuthorizationError) {
                            repo.api.deleteRecord(fid, target.id)
                        }
                    },
                    onSuccess = {
                        editRecord = null
                        selectedSavedKey = null
                        refresh++
                    },
                )
            },
            session = session,
        )
    }
}

/** The two cards above the timeline: what the person has, and what they react to. Everything else a
 *  person's history holds is on the timeline below them. Twin: web `MedicalHistoryPage.tsx` and iOS
 *  `MedicalHistoryScreen.swift`. */
internal fun medicalHistorySections(
    memberId: String,
    records: List<RecordOut>,
    complete: Boolean = true,
    hubs: List<HubSummaryOut> = emptyList(),
    showResolved: Boolean = false,
    onToggleResolved: () -> Unit = {},
    selectedKey: String? = null,
    selectionEnabled: Boolean = false,
    onRecord: (RecordOut) -> Unit = {},
    onOpenHub: (String) -> Unit = {},
    onOpenAllergies: () -> Unit = {},
    /** Opens the add form on this record type; null for someone who can't add. */
    onAdd: ((String) -> Unit)? = null,
): List<RecordSection> = buildList {
    fun selected(r: RecordOut) = if (selectionEnabled) selectedKey == MedicalHistorySelection.Record(r.id).savedKey else null
    fun isResolved(r: RecordOut) = recordStatus(r) == "Resolved"
    // A private entry that was left out may be a current one, so that wording comes first.
    fun none(anyResolved: Boolean) = noAllergiesText(memberId).let { if (anyResolved && it != PRIVATE_NONE_SHOWN) "None current." else it }

    val (resolved, ongoing) = records.filter { it.record_type == "condition" }
        .sortedByDescending { recordSortKey(it) }.partition(::isResolved)
    // An unfinished read says so above the cards; no card may say there are none then.
    if (ongoing.isNotEmpty() || resolved.isNotEmpty() || complete) add(RecordSection(
        "Conditions",
        (if (showResolved) ongoing + resolved else ongoing).map { record ->
            val hub = hubForRecord(hubs, record.id)?.takeUnless { it.hidden }
            RecordRow(
                record.title,
                conditionWhen(record).ifBlank { null },
                recordTag(record)?.let { RowTrail.Tag(it.first, it.second) },
                onClick = { onRecord(record) },
                selected = selected(record),
                leading = { KindTile("condition") },
                extra = hub?.let { { CardLink("Open ${hubPageName(it, record.title)}") { onOpenHub(it.id) } } },
            )
        },
        action = onAdd?.let { { AddAction("Add a condition") { it("condition") } } },
        footer = {
            if (ongoing.isEmpty() && complete) MutedText(none(resolved.isNotEmpty()))
            if (resolved.isNotEmpty()) TextButton(onClick = onToggleResolved, contentPadding = PaddingValues(0.dp)) {
                Text(if (showResolved) "Hide resolved" else "${resolved.size} resolved")
            }
        },
    ))

    val allergies = records.filter { it.record_type == "allergy" || it.record_type == "intolerance" }
    val current = allergies.filterNot(::isResolved).sortedByDescending { allergySeverityRank(it.details?.get("severity")) }
    if (allergies.isNotEmpty() || complete) add(RecordSection(
        "Allergies",
        current.map { record ->
            RecordRow(
                record.title,
                listOfNotNull(
                    record.details?.get("reaction")?.takeIf { it.isNotBlank() },
                    severityLabel(record.details?.get("severity")),
                ).joinToString(" · ").ifBlank { recordKindLabel(record.record_type) },
                RowTrail.Chevron,
                onClick = { onRecord(record) },
                selected = selected(record),
                leading = { KindTile("allergy") },
            )
        },
        action = onAdd?.let { { AddAction("Add an allergy") { it("allergy") } } },
        footer = {
            if (current.isEmpty() && complete) MutedText(none(allergies.isNotEmpty()))
            CardLink("Open allergies page", onOpenAllergies)
        },
    ))
}

/** One timeline row: its kind's tile on a vertical spine, the title and "date · kind". A record or
 *  an episode opens its own page. */
@Composable
private fun TimelineEntry(item: HistoryItem, last: Boolean, selected: Boolean?, onOpen: ((MedicalHistorySelection) -> Unit)?) {
    Row(
        Modifier
            .fillMaxWidth()
            .height(IntrinsicSize.Min)
            .let { base -> if (selected == null) base else base.semantics { this.selected = selected } }
            .let { base -> if (item.opens != null && onOpen != null) base.clickable { onOpen(item.opens) } else base },
    ) {
        Box(Modifier.width(34.dp).fillMaxHeight(), contentAlignment = Alignment.TopCenter) {
            // Spine connecting to the next entry (skipped on the last of a year).
            if (!last) Box(
                Modifier.padding(top = 34.dp).width(2.dp).fillMaxHeight().background(MaterialTheme.colorScheme.outlineVariant),
            )
            KindTile(item.kind)
        }
        Column(
            Modifier
                .weight(1f)
                .padding(start = 4.dp, bottom = 10.dp)
                .clip(ControlShape)
                .let { base -> if (selected == true) base.background(MaterialTheme.colorScheme.secondaryContainer) else base }
                .padding(start = 8.dp, end = 8.dp, bottom = 6.dp),
        ) {
            Text(item.title, style = MaterialTheme.typography.titleSmall)
            Text(
                "${item.dateLabel ?: fmtDate(item.date)} · ${item.kind}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}
