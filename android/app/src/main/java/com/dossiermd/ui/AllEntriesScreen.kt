package com.dossiermd.ui

import com.dossiermd.data.workoutSessionHistory
import com.dossiermd.data.HISTORY_PAGE_LIMIT
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.*
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.withTimeoutOrNull
import java.time.LocalDate

internal data class FeedEntry(val id: String, val memberId: String, val date: String, val title: String,
    val source: String?, val provenance: String, val route: String, val queued: Boolean = false,
    val scope: String = id.substringBefore(":").let { if (it in setOf("journal", "workout")) "$it:$memberId" else it },
    // A queued write the server refused on replay: still saved on this device, shown as "Needs review".
    // [failureStatus] is the refusing status itself, carried so the row can offer the way out
    // ([RefusedEntryActions]) rather than only naming the problem.
    val needsReview: Boolean = false, val failureStatus: Int? = null)
internal data class EntryFeed(val entries: List<FeedEntry>, val unavailable: List<String>,
    val failedScopes: Set<String> = emptySet(), val regimens: Map<String, SupplementOut> = emptyMap(), val retained: Int = 0)

internal fun feedSource(source: String?): String = when (source) {
    "voice" -> "Spoken"
    "manual", "home_test" -> "Typed"
    "health_connect", "device", "libreview", "cgm", "wearable" -> "Device"
    else -> "Other"
}

/** One scope's share of the feed. Each concurrent read owns its own buffers, so a fan-out can
 *  never interleave two scopes' appends, and the slices are merged in a fixed order afterwards. */
private class FeedSlice {
    val entries = mutableListOf<FeedEntry>()
    val unavailable = mutableListOf<String>()
    val failedScopes = mutableSetOf<String>()
    var regimens: Map<String, SupplementOut> = emptyMap()

    /** One read against the feed's shared deadline; a failure is recorded, never thrown. */
    suspend fun read(label: String, scope: String, deadlineAt: Long, block: suspend () -> Unit) {
        try {
            withTimeoutOrNull((deadlineAt - System.currentTimeMillis()).coerceAtLeast(1L)) { block() }
                ?: throw java.io.InterruptedIOException("$label timed out")
        } catch (error: CancellationException) { throw error }
        catch (error: Exception) {
            unavailable += label
            // A server refusal must remove old records, especially revoked journal access.
            if (error !is retrofit2.HttpException || error.code() !in 400..499) failedScopes += scope
        }
    }

    fun mergeInto(target: FeedSlice) {
        target.entries += entries
        target.unavailable += unavailable
        target.failedScopes += failedScopes
        if (regimens.isNotEmpty()) target.regimens = target.regimens + regimens
    }
}

/**
 * Bounded history, no fabricated timestamps or source labels for date-only journal records.
 *
 * The scopes are read CONCURRENTLY under ONE deadline. They used to run one
 * after another inside a single effect with no outer bound, so on a network that associates but
 * never routes — the case the offline deadlines exist for — the feed sat on a skeleton for up to
 * ~100 s while five to seven reads each paid their own socket timeout in turn. The deadline is
 * shared rather than per-read, so the whole feed is bounded by
 * [OfflinePolicy.READ_DEADLINE_MS] no matter how many people the household has; and it is applied
 * per scope rather than to the set, so one slow scope degrades to "unavailable" instead of taking
 * the other four down with it.
 */
internal suspend fun loadEntryFeed(repo: DossierMDRepository, session: Session, start: String, end: String, limit: Int, memberId: String? = null, unlocked: Boolean = true): EntryFeed = coroutineScope {
    val fid = session.activeFamilyId
    val measurementWindow = measurementFetchBounds(TimeRangeSel("custom", start, end))
    val startInstant = LocalDate.parse(start).atStartOfDay(displayZone()).toInstant().toString()
    val endInstant = LocalDate.parse(end).plusDays(1).atStartOfDay(displayZone()).toInstant().minusNanos(1).toString()
    val deadlineAt = System.currentTimeMillis() + OfflinePolicy.READ_DEADLINE_MS

    val measurements = async {
        FeedSlice().apply {
            if (session.flag("measurements")) read("Measurements", "measurement", deadlineAt) {
                entries += measurementRequestBounds(start = measurementWindow.start, end = measurementWindow.end, tz = measurementWindow.tz).let { measurementBounds -> repo.api.measurements(fid, memberId = memberId, start = measurementBounds.start, end = measurementBounds.end, limit = limit, tz = measurementBounds.tz) }.map {
                    FeedEntry("measurement:${it.id}", it.member_id, it.measured_at, "${prettyMetric(it.metric_type, it.custom_metric)} ${it.display()}",
                        // The chart of the series you tapped, not whichever series was logged last.
                        it.source, sourceLabel(it.source, it.source_label, it.source_app),
                        personMetricRoute(it.member_id, seriesKeyOf(it)))
                }
            }
        }
    }
    val sleep = async {
        FeedSlice().apply {
            if (session.flag("sleep")) read("Sleep", "sleep", deadlineAt) {
                entries += repo.api.sleepEntries(fid, memberId = memberId, start = start, end = end, limit = limit).map {
                    FeedEntry("sleep:${it.id}", it.member_id, it.night_of, "Sleep · ${fmtDuration(it.duration_min)}", it.source,
                        sourceLabel(it.source, null), "sleep/${it.member_id}")
                }
            }
        }
    }
    val doses = async {
        FeedSlice().apply {
            if (session.flag("supplements") || session.flag("medications")) read("Doses", "dose", deadlineAt) {
                // An aggregate even with a person filter: same policy as Today's queued feed.
                // iOS has no multi-domain entry-feed counterpart.
                regimens = repo.api.supplements(fid, memberId = memberId, includeInactive = true)
                    .filter { (memberId == null || it.member_id == memberId) && aggregateRegimenVisible(it, session.selfMemberId, unlocked, false) }
                    .associateBy { it.id }
                entries += repo.api.supplementIntakes(fid, memberId = memberId, start = start, end = end, limit = limit).filter {
                    val kind = regimens[it.supplement_id]?.kind
                    when (kind) {
                        "medication" -> session.flag("medications")
                        null -> session.flag("medications") && session.flag("supplements")
                        else -> session.flag("supplements")
                    }
                }.map {
                    FeedEntry("dose:${it.id}", it.member_id, it.taken_at?.let { time -> if ('T' in time) time else "${it.taken_on}T$time" } ?: it.taken_on,
                        "${regimens[it.supplement_id]?.name ?: "Dose"} ${if (it.isTaken) "taken" else "skipped"}", it.source, sourceLabel(it.source, null), if (regimens[it.supplement_id]?.kind == "medication") "medications" else "supplements")
                }
            }
        }
    }
    val adHocDoses = async {
        FeedSlice().apply {
            if (session.flag("medications")) read("Ad-hoc doses", "ad-hoc-dose", deadlineAt) {
                entries += repo.api.doses(fid, memberId = memberId, start = startInstant, end = endInstant, limit = limit).map {
                    FeedEntry("ad-hoc-dose:${it.id}", it.member_id, it.taken_at,
                        listOfNotNull(it.name, it.amount?.let(::trim), it.unit).joinToString(" "),
                        it.source, sourceLabel(it.source, null), "person/${it.member_id}")
                }
            }
        }
    }
    // Journal visibility stays enforced by the API; skip private journals belonging to others.
    val people = async {
        val slice = FeedSlice()
        if (session.flag("journal") || session.flag("exercise")) {
            var roster: List<MemberDto> = emptyList()
            slice.read("People's entries", "people", deadlineAt) {
                roster = repo.api.members(fid).filter { it.linked_unit_name == null && (memberId == null || it.id == memberId) }
            }
            coroutineScope {
                roster.map { member ->
                    async {
                        val own = FeedSlice()
                        if (session.flag("journal") && (member.user_id == session.me.id || member.id == session.selfMemberId || member.journal_visibility == "family")) {
                            own.read("Journal · ${member.display_name}", "journal:${member.id}", deadlineAt) {
                                own.entries += repo.api.journalEntries(fid, member.id, start, end).map {
                                    FeedEntry("journal:${it.id}", member.id, it.entry_date, "Journal entry", null,
                                        "Source not recorded", "journal")
                                }
                            }
                        }
                        if (session.flag("exercise")) {
                            own.read("Exercise · ${member.display_name}", "workout:${member.id}", deadlineAt) {
                                // Pages of 500 until `limit` rows (a larger `limit` is a 422).
                                own.entries += repo.api.workoutSessionHistory(fid, member.id, start, end, maxPages = (limit + HISTORY_PAGE_LIMIT - 1) / HISTORY_PAGE_LIMIT).items.take(limit).map {
                                    FeedEntry("workout:${it.id}", member.id, it.started_at ?: it.performed_on,
                                        it.title ?: it.activity_type.replace('_', ' '), it.source, sourceLabel(it.source, null), "exercise/${member.id}")
                                }
                            }
                        }
                        own
                    }
                }.awaitAll()
            }.forEach { it.mergeInto(slice) }
        }
        slice
    }

    // Merged in the order the feed has always reported them: a concurrent read must not change
    // which label a user sees first in "some entries are unavailable".
    val merged = FeedSlice()
    listOf(measurements, sleep, doses, adHocDoses, people).forEach { it.await().mergeInto(merged) }
    EntryFeed(sortFeedEntries(merged.entries.filter { memberId == null || it.memberId == memberId }),
        merged.unavailable, merged.failedScopes, merged.regimens)
}

@Composable
fun AllEntriesScreen(vm: MainViewModel, session: Session, onNavigate: (String) -> Unit,
    today: LocalDate = LocalDate.now(displayZone()), memberId: String? = null, memberName: String? = null, onBack: (() -> Unit)? = null) {
    var days by rememberSaveable { mutableIntStateOf(30) }
    var limit by rememberSaveable { mutableIntStateOf(100) }
    var refresh by remember { mutableIntStateOf(0) }
    var source by rememberSaveable { mutableStateOf("All") }
    val members by load(session.activeFamilyId) { vm.repo.api.members(session.activeFamilyId) }
    val pending = rememberPendingWrites(vm.repo, session.activeFamilyId, session.me.id)
    val scope = listOf(vm.repo, memberId, session.activeFamilyId, session.me.id, session.selfMemberId, session.featureFlags, session.me.hidden_features, days, limit, today, displayZone())
    var feed by remember(scope) { mutableStateOf<EntryFeed?>(null) }
    var loading by remember(scope) { mutableStateOf(true) }
    val list = remember(scope) { Any() }
    ForgetClosedList(list)
    LaunchedEffect(scope, refresh, pending, OfflineState.recoveryVersion) {
        val begun = PrivateOmitted.begin(list)
        loading = true
        try {
            HiddenShell.awaitShown()
            val next = loadEntryFeed(vm.repo, session, today.minusDays(days - 1L).toString(), today.toString(), limit, memberId, !vm.locked)
            feed = retainFailedFeed(feed, next)
            // A refused source keeps no old rows, so only a failed one leaves the list as it was.
            if (next.failedScopes.isEmpty()) PrivateOmitted.answered(list, begun)
        } finally { loading = false }
    }
    val projected = projectQueuedEntries(pending, session, feed?.regimens.orEmpty())
    val start = today.minusDays(days - 1L).toString()
    val visible = sortFeedEntries(feed?.entries.orEmpty() + projected.entries)
        // A row the server REFUSED is exempt from the date window. The 4xx most likely to
        // produce one is a wrong device clock ("measured_at cannot be in the future" from a
        // phone reset to its manufacture date), so the entry the replay notification tells the
        // user to clear is precisely the one dated outside every window this screen offers —
        // and no amount of "Show 30 more days" reaches a future-dated one. `needsReview`
        // defaults false and is set only by the queued projector, so a synced row cannot
        // slip through here.
        .filter {
            it.needsReview || (feedDay(it.date) >= start && feedDay(it.date) <= today.toString())
        }
        .filter { memberId == null || it.memberId == memberId }
        .filter { source == "All" || feedSource(it.source) == source }
    val hasQueuedState = visible.any { it.queued } || projected.undisplayed > 0
    LazyScreenColumn(if (memberId == null) "Everything logged" else "Timeline", eyebrow = if (memberId == null) "Track · History" else "Records · History", intro = if (memberId == null) "Everyone, with where each entry came from" else memberName, onBack = onBack, trailing = {}, titleVariant = if (memberId == null && !hasQueuedState) ScreenTitleVariant.PROMINENT else ScreenTitleVariant.STANDARD) {
        item {
            SegmentedControl(listOf("All", "Spoken", "Device", "Typed", "Other").map { it to if (it == "Device") "Devices" else it }, source, { source = it })
        }
        val missing = feed?.unavailable.orEmpty()
        if (loading && feed == null && visible.isEmpty()) {
            item { MutedText("Loading entries…") }
            items(4) {
                Box(Modifier.fillMaxWidth().height(62.dp).background(MaterialTheme.colorScheme.surfaceVariant, CardShape))
            }
        } else if (loading) item { MutedText("Refreshing entries…") }
        if (memberId == null && projected.undisplayed > 0) item {
            val n = projected.undisplayed
            MutedText(
                if (n == 1) {
                    "1 queued entry could not be displayed. It remains saved for syncing."
                } else {
                    "$n queued entries could not be displayed. They remain saved for syncing."
                },
            )
        }
        // Entries the server REFUSED that this screen cannot draw a row for: a kind newer or
        // older than this build, or a domain the user switched off. They will never send on
        // their own and only the user can clear them, so they get a card of their own rather
        // than a count — identified by idempotency key alone, which is what lets one card
        // serve both causes without decoding a body or naming a domain that is switched off.
        if (memberId == null && projected.undisplayedRefused.isNotEmpty()) item {
            SectionCard("Entries that need review") {
                MutedText(REFUSED_ENTRY_RECEIPT)
                projected.undisplayedRefused.forEach { refusal ->
                    RefusedEntryActions(
                        queue = vm.repo.offlineQueue(),
                        idempotencyKey = refusal.idempotencyKey,
                        failureStatus = refusal.failureStatus,
                        noun = "entry",
                        editable = session.canEdit,
                    )
                }
            }
        }
        if (missing.isNotEmpty()) item {
            SectionCard("Some entries could not be loaded") {
                Text(missing.joinToString(" · "), style = MaterialTheme.typography.bodySmall)
                if ((feed?.retained ?: 0) > 0) MutedText("Previously loaded entries are shown for these sources.")
                TextButton(onClick = { refresh++ }) { Text("Try again") }
            }
        }
        if (!loading && visible.isEmpty()) item { MutedText(if (missing.isEmpty()) "No entries in this view yet." else "Entries from unavailable sources may be missing.") }
        visible.groupBy { feedDay(it.date) }.forEach { (day, entries) ->
            item(key = "day:$day") { SectionLabel(when (day) { today.toString() -> "Today"; today.minusDays(1).toString() -> "Yesterday"; else -> fmtDate(day) }) }
            items(entries, key = { it.id }) { entry ->
                SectionCard(onClick = if (entry.queued) null else { { ActivePerson.memberId = entry.memberId; onNavigate(entry.route) } },
                    tone = if (entry.queued) queuedTone(entry) else null) {
                    val largeText = androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.3f
                    val tone = when (feedSource(entry.source)) { "Spoken" -> Tone.TEAL; "Device" -> Tone.STEEL; else -> Tone.MUTED }
                    val time = if ('T' in entry.date) fmtTime(feedInstant(entry.date).atZone(displayZone()).toLocalTime()) else null
                    val provenanceTag = if (feedSource(entry.source) == "Spoken") "Voice" else feedSource(entry.source)
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                        if (!largeText && !entry.queued) StatusTag(provenanceTag, tone)
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(entry.title, style = MaterialTheme.typography.titleSmall)
                            Text(listOfNotNull(members?.getOrNull()?.find { it.id == entry.memberId }?.display_name,
                                entry.provenance.takeIf { it.isNotBlank() }).joinToString(" · "), style = MaterialTheme.typography.bodySmall,
                                color = if (entry.queued) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant)
                            if (largeText) StatusTag(if (entry.queued) queuedStatusLabel(entry) else provenanceTag, if (entry.queued) queuedTone(entry) else tone)
                            if (time != null && (largeText || entry.queued)) Text(time,
                                style = MaterialTheme.typography.bodySmall.tabular(), color = if (entry.queued) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        if (!largeText) {
                            if (entry.queued) Text(queuedStatusLabel(entry), style = MaterialTheme.typography.labelMedium)
                            else if (time != null) Text(time, style = MaterialTheme.typography.bodySmall.tabular(),
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                    // The way out of a refusal, on the ONE screen that draws every queued kind.
                    // A refused entry is retained now rather than deleted, and the replay
                    // notification tells the user to open the app and retry or discard it — but
                    // the affordance existed only on Journal, Cycle and the Exercise screen's own
                    // copy, so for the other twelve kinds that instruction named a control that
                    // was nowhere in the app and the row could never be cleared.
                    if (entry.queued) RefusedEntryActions(
                        queue = vm.repo.offlineQueue(),
                        idempotencyKey = entry.id.removePrefix("queued:"),
                        failureStatus = entry.failureStatus,
                        noun = "entry",
                        editable = session.canEdit,
                    )
                }
            }
        }
        item {
            TextButton(onClick = { limit += 100 }) { Text("Load more entries in this period") }
            TextButton(onClick = { days += 30 }) { Text("Show 30 more days") }
            MutedText("Last $days days · Measurements, sleep, doses, journal and exercise. Open a synced entry to view its source records.")
        }
    }
}
