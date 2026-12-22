package com.dossiermd.ui

import com.dossiermd.data.episodeHistory
import com.dossiermd.data.labPanelHistory
import com.dossiermd.data.CollectedHistory
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Bolt
import androidx.compose.material.icons.outlined.Event
import androidx.compose.material.icons.outlined.Favorite
import androidx.compose.material.icons.outlined.MedicalServices
import androidx.compose.material.icons.outlined.PersonalInjury
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Timeline
import androidx.compose.material.icons.outlined.Vaccines
import androidx.compose.material.icons.outlined.Warning
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.FlagResolution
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
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

/** One dated item on a person's combined medical-history timeline. */
// [date] orders and groups the timeline: an ISO day, a bare "YYYY" for a year-only record (it sorts
// after that year's days) or "" for "Date unknown" (its own last group). [dateLabel] overrides the
// rendered day so a year is never drawn as a made-up day.
private data class HistoryItem(val date: String, val title: String, val kind: String, val dateLabel: String? = null)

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

private fun prettyType(s: String): String = s.replace('_', ' ').replaceFirstChar { it.uppercase() }

/** Category → editorial tone + icon for the timeline spine (mirrors web PersonTimeline). */
private fun categoryStyle(kind: String): Pair<Tone, ImageVector> {
    val k = kind.lowercase()
    return when {
        "condition" in k -> Tone.CLAY to Icons.Outlined.Favorite
        "medication" in k -> Tone.PLUM to Icons.Outlined.Medication
        "allerg" in k || "intoleran" in k -> Tone.OCHRE to Icons.Outlined.Warning
        "lab" in k || "test" in k -> Tone.STEEL to Icons.Outlined.Science
        "measurement" in k -> Tone.SAGE to Icons.Outlined.Timeline
        "immunis" in k || "immuniz" in k || "vaccin" in k -> Tone.TEAL to Icons.Outlined.Vaccines
        "procedure" in k || "surg" in k -> Tone.STEEL to Icons.Outlined.MedicalServices
        "incident" in k -> Tone.CLAY to Icons.Outlined.PersonalInjury
        "episode" in k -> Tone.SAGE to Icons.Outlined.Bolt
        "supplement" in k -> Tone.SAGE to Icons.Outlined.Medication
        "appointment" in k || "visit" in k || "screening" in k -> Tone.TEAL to Icons.Outlined.Event
        else -> Tone.MUTED to Icons.Outlined.Event
    }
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
        start.isNotBlank() -> "since $start"
        else -> ""
    }
}

/** The canonical start label (ui/Records.kt), or "" when the date is unknown. */
private fun recordStartLabel(r: RecordOut): String =
    if (recordDateGroup(r) == RecordDateGroup.Unknown) "" else recordDateLabel(r)

/** The bare year a row's trail shows, or null for "Date unknown". */
private fun recordYearTrail(r: RecordOut): String? = when (val g = recordDateGroup(r)) {
    is RecordDateGroup.Day -> g.date.take(4)
    is RecordDateGroup.Year -> g.year.toString().padStart(4, '0')
    RecordDateGroup.Unknown -> null
}

/** Conditions are ongoing "since" a start date; bounded records are not. */
private fun recordDetailWhen(r: RecordOut): String {
    if (r.record_type == "condition") return conditionWhen(r)
    val start = recordStartLabel(r)
    val end = r.ended_on?.takeIf { it.isNotBlank() }?.let { fmtDate(it) }.orEmpty()
    return when {
        start.isNotBlank() && end.isNotBlank() -> "$start → $end"
        start.isNotBlank() -> start
        else -> end
    }
}

/**
 * Medical-history summary: conditions, procedures and bounded episodes. The full
 * chronological timeline remains lazy and available under disclosure, including
 * calendar events, lab panels and immunisations from the existing web-twin sources.
 */
@Composable
fun MedicalHistoryScreen(
    vm: MainViewModel,
    session: Session,
    preselectMemberId: String? = null,
    /** Opens the per-diagnosis dashboard for a condition, as the web record detail does. */
    onOpenConditionHub: (String) -> Unit = {},
    onOpenAllergies: (String) -> Unit = {},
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
        MedicalHistoryAuthorizationOwner(vm, session, owner, onOpenConditionHub, onOpenAllergies)
    }
}

@Composable
private fun MedicalHistoryAuthorizationOwner(
    vm: MainViewModel,
    session: Session,
    owner: MedicalHistoryUiOwner,
    onOpenConditionHub: (String) -> Unit,
    onOpenAllergies: (String) -> Unit,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            "Medical history",
            eyebrow = "Records",
            intro = "Diagnoses, procedures and bounded episodes on one timeline.",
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
    // The record being edited from its detail — the same sheet the person page uses, so a
    // diagnosis is edited and deleted where it is read (web RecordDetailDialog's Edit/Delete).
    var editRecord by remember(memberId) { mutableStateOf<RecordOut?>(null) }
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
            emptyList()
        } else {
            medicalHistoryOwnedRequest(onAuthorizationError) {
                repo.api.records(fid, memberId)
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

    val records = recordsState.data.orEmpty().filter { it.member_id == memberId }
    val episodes = episodeHistory.items.orEmpty().filter { it.member_id == memberId }

    // Assembled before the list so the body is a single top-level LazyColumn (a decades-long
    // timeline renders only its visible rows). The read states above return emptyList when
    // memberId is null, so this is safe to compute unconditionally.
    val timeline = buildList {
        records.forEach { r ->
            add(HistoryItem(recordSortKey(r), r.title, prettyType(r.record_type), recordDateLabel(r)))
        }
        eventsState.data.orEmpty().forEach { e ->
            // Recurring self-log nudges (supplement doses, measurement/sleep/cycle/check-in/
            // assessment reminders — e.g. "Take Vitamin C") are a living schedule, not medical
            // history — they belong in the Reminders tab, never the history timeline.
            if (e.scheduled_for.isNotBlank() && e.event_type !in REMINDER_EVENT_TYPES) {
                val kind = prettyType(e.event_type) + (if (e.status != "scheduled") " · ${prettyType(e.status)}" else "")
                add(HistoryItem(e.scheduled_for, e.title.ifBlank { prettyType(e.event_type) }, kind))
            }
        }
        labHistory.items.orEmpty().forEach { p ->
            if (p.collected_on.isNotBlank()) {
                add(HistoryItem(p.collected_on, p.panel_name.ifBlank { prettyType(p.panel_type) }, "Lab panel"))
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
            add(HistoryItem(episodeDay(e), episodeKindLabel(e.kind), "Episode · " + episodeDuration(e)))
        }
    }.sortedByDescending { it.date }

    val twoPane = isTwoPane()
    var showTimeline by rememberSaveable(readOwner, memberId) { mutableStateOf(false) }
    var selectedSavedKey by rememberSaveable(
        readOwner,
        memberId,
        refresh,
    ) { mutableStateOf<String?>(null) }
    val selection = MedicalHistorySelection.restore(selectedSavedKey)
    val summaryRecords = records.filter {
        it.record_type == "condition" || it.record_type == "procedure" || it.record_type == "surgery"
    }
    val selectedRecord = (selection as? MedicalHistorySelection.Record)?.let { selected ->
        summaryRecords.firstOrNull { it.id == selected.id }
    }
    val selectedEpisode = (selection as? MedicalHistorySelection.Episode)?.let { selected ->
        episodes.firstOrNull { it.id == selected.id }
    }
    val summaryError = recordsState.error ?: episodesState.error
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
        if (selection != null && (summaryError != null || disappeared)) {
            selectedSavedKey = null
        }
    }
    fun openAddRecord() {
        selectedSavedKey = null
        addOpen = true
    }
    val summary = medicalHistorySections(
        records,
        episodes,
        memberName = { id -> members.find { it.id == id }?.display_name },
        selectionEnabled = twoPane,
        selectedKey = selectedSavedKey.takeIf { summaryError == null },
        onRecord = {
            selectedSavedKey = MedicalHistorySelection.Record(it.id).savedKey
        },
        onEpisode = {
            selectedSavedKey = MedicalHistorySelection.Episode(it.id).savedKey
        },
    )

    // First-run setup is keyed on RECORDS being empty (not the whole timeline) and, when shown,
    // takes over the view (hiding the timeline) — parity with the web MedicalHistoryPage.
    //
    // `recordsState.data` is null on a failed read, so records alone are honest here. The
    // EPISODES read was not: a person whose records are genuinely empty but whose episodes
    // failed to load got the "Add a condition or diagnosis" wizard over the top of the failure,
    // and the wizard returns @LazyScreenColumn before the `summaryError` branch below could say
    // so. The first run is offered only when nothing in the timeline is in doubt.
    val recEmpty = recordsState.data?.isEmpty() == true
    val histFirstRun = memberId != null && recEmpty && summaryError == null &&
        onboardingActive(session, "records")

    val listPane: @Composable () -> Unit = {
        LazyScreenColumn(
            "Medical history",
            eyebrow = "Records",
            intro = "Diagnoses, procedures and bounded episodes on one timeline.",
            // ONE add control, pinned, so a diagnosis can be added without scrolling past a
            // lifetime of history first (it was a text link emitted after every summary card).
            footer = if (editable && memberId != null && !histFirstRun) ({
                androidx.compose.material3.Button(
                    onClick = ::openAddRecord,
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                ) { Text("Add a record") }
            }) else null,
        ) {
            item { memberId?.let { id -> TextButton(onClick = { onOpenAllergies(id) }) { Text("Allergies") } } }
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
                        description = "Record conditions, procedures, visits and more — your medical timeline builds up like the preview behind this.",
                        primaryLabel = "Add a condition or diagnosis",
                        onPrimary = ::openAddRecord,
                        onSkip = { vm.markOnboarding("records", "skipped") },
                    )
                }
            } else {
                when {
                    summaryError != null -> {
                        item {
                            SectionReadError(
                                "Could not load medical history. Please try again.",
                                onRetry = { refresh++ },
                            )
                        }
                    }
                    (recordsState.data == null && recordsState.loading) ||
                        (episodesState.data == null && episodesState.loading) -> {
                        item { CenteredLoader() }
                    }
                    summary.isNotEmpty() -> {
                        item(key = "history-summary") { RecordListBody(summary) }
                    }
                }
                // Events, lab results and immunisations feed only the timeline. A failed read is
                // not an empty history: name what didn't load (web PersonTimeline names each
                // failed category) and say "No dated history yet" only once every source landed.
                val timelineFailed = listOf(
                    "events" to eventsState,
                    "lab results" to labsState,
                    "immunisations" to immsState,
                ).filter { it.second.error != null && it.second.data == null }.map { it.first }
                if (timelineFailed.isNotEmpty()) {
                    item(key = "timeline-read-error") {
                        SectionReadError(
                            "We can't tell you about this person's ${timelineFailed.joinToString(", ")} yet — this didn't load. Nothing has been lost.",
                            onRetry = { refresh++ },
                        )
                    }
                }
                // Only resolved-off/hidden labs leave the required sources; pending/error stays incomplete.
                // Twins: web PersonTimeline; iOS MedicalHistoryScreen.historySources.
                val labsExcluded = session.flagResolution == FlagResolution.RESOLVED && !session.flag("labs")
                val allSourcesLanded = recordsState.data != null && eventsState.data != null &&
                    (labsExcluded || labsState.data != null) && immsState.data != null && episodesState.data != null
                if (timeline.isEmpty() && summary.isEmpty() && allSourcesLanded) {
                    item {
                        BlurredPreview(
                            title = "No dated history yet",
                            description = "Add records, events, lab panels or immunisations — your timeline fills in like the preview behind this.",
                            sample = SampleKind.LIST,
                        )
                    }
                } else if (timeline.isNotEmpty()) {
                    item(key = "timeline-disclosure") {
                        TextButton(
                            onClick = { showTimeline = !showTimeline },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text(if (showTimeline) "Hide full timeline" else "Full timeline")
                        }
                    }
                    if (showTimeline) {
                        // The label makes it explicit that the summary above is a pin, not a filter:
                        // appointments, tests, scans and immunisations are all still here.
                        item(key = "timeline-label") { SectionLabel("Full timeline") }
                        // Timeline entries have no stable unique id, so they deliberately remain
                        // ordinary, non-selectable rows and use positional keys.
                        timeline.groupBy { it.date.take(4) }.forEach { (year, yearItems) ->
                            item(key = "year-$year") {
                                Text(
                                    year.ifEmpty { RecordCopy.YEAR_GROUP_UNKNOWN },
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.SemiBold,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.padding(top = 6.dp, bottom = 4.dp),
                                )
                            }
                            itemsIndexed(yearItems) { i, entry ->
                                TimelineEntry(entry, last = i == yearItems.lastIndex)
                            }
                        }
                    }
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

    val hubMemberId = selectedRecord?.takeIf { it.record_type == "condition" && session.flag("condition_hubs") }?.member_id
    val selectedHubs = if (hubMemberId != null) key(fid, hubMemberId) {
        load(listOf(fid, hubMemberId, HubsRefresh.layout)) { repo.api.memberHubs(fid, hubMemberId) }.value
    } else null
    val hubForSelected = selectedRecord?.let { r ->
        selectedHubs?.getOrNull()?.let { hubForRecord(it, r.id) }?.takeUnless { it.hidden }
    }

    val detailPane: @Composable (onBack: (() -> Unit)?) -> Unit = { onBack ->
        when {
            selectedRecord != null && summaryError == null -> {
                key(MedicalHistorySelection.Record(selectedRecord.id).savedKey) {
                    ScreenColumn(
                        selectedRecord.title,
                        eyebrow = "Records",
                        intro = "Medical record details.",
                        onBack = onBack,
                        // Edit sits beside the record it edits; delete
                        // lives inside that sheet behind its confirmation.
                        footer = if (editable) ({
                            androidx.compose.material3.Button(
                                onClick = { editRecord = selectedRecord },
                                modifier = Modifier.fillMaxWidth(),
                                shape = RoundedCornerShape(12.dp),
                            ) { Text("Edit") }
                        }) else null,
                    ) {
                        MedicalHistoryRecordDetailBody(selectedRecord)
                        hubForSelected?.let { hub ->
                            TextButton(onClick = { onOpenConditionHub(hub.id) }) {
                                Text("Open ${hub.title} →")
                            }
                        }
                    }
                }
            }
            selectedEpisode != null && summaryError == null -> {
                key(MedicalHistorySelection.Episode(selectedEpisode.id).savedKey) {
                    ScreenColumn(
                        episodeKindLabel(selectedEpisode.kind),
                        eyebrow = "Records",
                        intro = "Bounded episode details.",
                        onBack = onBack,
                    ) {
                        MedicalHistoryEpisodeDetailBody(selectedEpisode)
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
    val detailShown = summaryError == null && (selectedRecord != null || selectedEpisode != null)
    if (twoPane) {
        ListDetailLayout(list = listPane, detail = { detailPane(null) })
    } else if (detailShown) {
        BackHandler(enabled = true) { selectedSavedKey = null }
        detailPane { selectedSavedKey = null }
    } else {
        listPane()
    }

    val recordWrite = rememberCreateFormWrite(repo, fid,
        listOf("record-action", readOwner, authorizationGeneration), failureMessage = ::recordWriteError)
    val recordCreateWrite = rememberCreateFormWrite(repo, fid,
        listOf(readOwner, authorizationGeneration),
        failureMessage = ::recordWriteError,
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
    editRecord?.let { target ->
        AddRecordDialog(
            memberId = target.member_id,
            repo = repo,
            familyId = fid,
            preferredTaxonomy = preferred,
            onReadFailure = { failure -> onAuthorizationError(failure) },
            busy = recordWrite.busy, error = recordWrite.error,
            existing = target,
            onRepairCatalogCode = if (editable) ({
                recordWrite.run("Couldn't correct the code. Try again.",
                    write = { medicalHistoryOwnedRequest(onAuthorizationError) { repo.repairCatalogRecord(fid, target.id) } },
                    onSuccess = { editRecord = null; refresh++; HubsRefresh.bump(HubRefreshKind.DATA) })
            }) else null,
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

@Composable
private fun MedicalHistoryRecordDetailBody(record: RecordOut) {
    Column {
        MutedText(recordDetailWhen(record))
        record.body?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
        codedTermLabel(record.code_system, record.code, record.code_display)?.let {
            MutedText(it)
        }
        record.details.orEmpty().forEach { (key, value) ->
            if (value.isNotBlank()) {
                MutedText("${prettyType(key)}: $value")
            }
        }
    }
}

@Composable
private fun MedicalHistoryEpisodeDetailBody(episode: EpisodeOut) {
    Column {
        MutedText("${fmtDate(episodeDay(episode))} · ${episodeDuration(episode)}")
        episode.notes?.let { MutedText(it) }
        episode.fields.orEmpty().forEach { (key, value) ->
            MutedText("${prettyType(key)}: $value")
        }
    }
}

/** v3's three record sections, keeping record dates, episode timing and details truthful. */
internal fun medicalHistorySections(
    records: List<RecordOut>,
    episodes: List<EpisodeOut>,
    memberName: (String) -> String?,
    selectionEnabled: Boolean = false,
    selectedKey: String? = null,
    onRecord: (RecordOut) -> Unit = {},
    onEpisode: (EpisodeOut) -> Unit = {},
): List<RecordSection> = buildList {
    val conditions = records.filter { it.record_type == "condition" }
        .sortedWith(compareBy<RecordOut> { it.ended_on != null }.thenByDescending { recordSortKey(it) })
    if (conditions.isNotEmpty()) add(RecordSection("Conditions & diagnoses", conditions.map { record ->
        RecordRow(record.title, listOfNotNull(memberName(record.member_id), conditionWhen(record).takeIf { it.isNotBlank() },
            record.details?.get("status")).joinToString(" · "),
            recordStatus(record).let { status -> RowTrail.Tag(status, if (status == "Resolved") Tone.MUTED else Tone.OCHRE) },
            onClick = { onRecord(record) },
            selected = if (selectionEnabled) {
                selectedKey == MedicalHistorySelection.Record(record.id).savedKey
            } else {
                null
            })
    }))
    val procedures = records.filter { it.record_type in listOf("procedure", "surgery") }.sortedByDescending { recordSortKey(it) }
    if (procedures.isNotEmpty()) add(RecordSection("Surgeries & procedures", procedures.map { record ->
        RecordRow(record.title, listOfNotNull(memberName(record.member_id), recordDateLabel(record),
            record.details?.get("facility")).joinToString(" · "),
            recordYearTrail(record)?.let { RowTrail.Plain(it) },
            onClick = { onRecord(record) },
            selected = if (selectionEnabled) {
                selectedKey == MedicalHistorySelection.Record(record.id).savedKey
            } else {
                null
            })
    }))
    if (episodes.isNotEmpty()) add(RecordSection("Episodes", episodes.sortedByDescending { it.started_at }.map { episode ->
        val duration = episode.ended_at?.let { end ->
            val ms = measuredMillis(end) - measuredMillis(episode.started_at)
            if (ms > 0 && ms % 86_400_000L == 0L) "${ms / 86_400_000L} d" else episodeDuration(episode)
        } ?: "Ongoing"
        RecordRow(episodeKindLabel(episode.kind), listOfNotNull(memberName(episode.member_id),
            episode.ended_at?.let { "resolved ${fmtDate(episodeDay(episode.copy(started_at = it)))}" }
                ?: "since ${fmtDate(episodeDay(episode))}").joinToString(" · "),
            RowTrail.Plain(duration),
            onClick = { onEpisode(episode) },
            selected = if (selectionEnabled) {
                selectedKey == MedicalHistorySelection.Episode(episode.id).savedKey
            } else {
                null
            })
    }))
}

/** One timeline row: a tone-coloured category icon on a vertical spine + title + coloured
 *  "date · Category" meta line. */
@Composable
private fun TimelineEntry(item: HistoryItem, last: Boolean) {
    val (tone, icon) = categoryStyle(item.kind)
    Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min)) {
        Box(Modifier.width(36.dp).fillMaxHeight()) {
            // Spine connecting to the next entry (skipped on the last of a year).
            if (!last) {
                Box(
                    Modifier
                        .align(Alignment.TopCenter)
                        .padding(top = 28.dp)
                        .width(2.dp)
                        .fillMaxHeight()
                        .background(MaterialTheme.colorScheme.outlineVariant),
                )
            }
            Box(
                Modifier
                    .align(Alignment.TopCenter)
                    .size(28.dp)
                    .clip(RoundedCornerShape(12.dp))
                    .background(toneTint(tone)),
                contentAlignment = Alignment.Center,
            ) {
                Icon(icon, contentDescription = null, tint = toneColor(tone), modifier = Modifier.size(16.dp))
            }
        }
        Column(Modifier.padding(start = 10.dp, bottom = 18.dp)) {
            Text(item.title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Medium)
            Row {
                Text(
                    "${item.dateLabel ?: fmtDate(item.date)} · ",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(
                    item.kind,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}
