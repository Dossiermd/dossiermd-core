package com.dossiermd.ui

import com.dossiermd.data.labPanelHistory
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.focusable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.dossiermd.data.*
import com.dossiermd.data.offline.ExplanationFenceMoved
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.LocalScreenBelow
import com.dossiermd.ui.design.LocalScreenTrailing
import com.dossiermd.ui.design.ModalBottomSheet
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.drop
import retrofit2.HttpException

/** Reuses the app's existing realtime connection; content never rides the event. */
object RecordExplanationsRefresh { var version by mutableStateOf(0); fun bump() { version++ } }

@Composable
fun rememberRecordExplanation(repo: DossierMDRepository, session: Session): ((SourceRef) -> Unit)? {
    var source by remember(session.me.id, session.activeFamilyId, repo.explanationScopeStamp()) { mutableStateOf<SourceRef?>(null) }
    if (!session.flag("record_explanations")) return null
    source?.let { ref -> key(session.me.id, session.activeFamilyId, ref, repo.explanationScopeStamp()) {
        RecordExplanation(repo, session, ref) { source = null }
    } }
    return { source = it }
}

@Composable
fun UnderstandRecordAction(onUnderstand: (() -> Unit)?) {
    if (onUnderstand != null) TextButton(onClick = onUnderstand) { Text("Understand this record") }
}

private data class ReaderOriginal(val source: SourceRef, val member: String?, val ownerId: String?)
private class OriginalReturnPosition { var offset: Int? = null }

private data class ReaderEvidence(val out: ExplanationOut, val block: EvidenceBlock, val key: String, val fromSaved: Boolean)

/** What the reader says when DossierMD could not be asked — never "this record is unavailable".
 *  Twin: iOS `LoadState.timedOutMessage`. */
internal const val EXPLANATION_UNREACHABLE = "Couldn't reach DossierMD. Check your connection and try again."

/** A read that failed for any other reason: an answer the app couldn't read, or a fault on the phone itself. */
internal const val EXPLANATION_READ_FAILED = "Couldn't load this. Try again."

/** The line for a failed read: [unavailable] only when DossierMD itself denied it ([explanationDenied]),
 *  and could-not-reach only when it did not answer, a proxy's page included. Twin: iOS
 *  `explanationReadFailure`. */
internal fun explanationReadFailure(e: Throwable, unavailable: String): String = when {
    explanationDenied(e) -> unavailable
    !explanationAnswered(e) && (e is HttpException || OfflinePolicy.isUnreachable(e)) -> EXPLANATION_UNREACHABLE
    else -> EXPLANATION_READ_FAILED
}

/** A reader write the client stopped waiting for may still have landed: unconfirmed, never
 *  "couldn't" ([UNCONFIRMED_WRITE_MESSAGE]). Twin: iOS `explanationWriteFailure`. */
private fun explanationWriteFailure(e: Throwable, copy: String): String =
    if (e is java.io.InterruptedIOException) UNCONFIRMED_WRITE_MESSAGE else copy

/** A source's current snapshot, or null when DossierMD itself says it can no longer be used
 *  ([explanationDenied]). A check that could not ask — a transport failure or deadline, a 5xx, an
 *  appliance's 401/403 or a proxy's HTML 404, an unreadable answer, or an answer from the saved copy —
 *  throws: a failed read, never evidence the source is gone. A cancellation (the caller left, or the
 *  saved-copy fence moved mid-check) is rethrown, and discovery ends on it silently. Twin: iOS
 *  `recheckExplanationSource` (`.current` / `.unchecked` / `.cancelled`). */
internal suspend fun recheckExplanationSource(repo: DossierMDRepository, family: String, ref: SourceRef): SourceSnapshot? {
    val opening = try { repo.openRecordExplanation(family, ref) } catch (e: HttpException) { if (!explanationDenied(e)) throw e; return null }
    // The saved copy answers only when DossierMD could not be asked (open() falls back on
    // explanationTransportFailure alone), so this is could-not-reach — an InterruptedIOException, as
    // saveQuestions' unanswered confirming read is — and a picked record says EXPLANATION_UNREACHABLE,
    // as iOS choose() does for `next.preview == nil`.
    return (opening.preview ?: throw java.io.InterruptedIOException("answered from the saved copy: DossierMD could not be asked")).source
}

/** Makes [ask] again when the saved copies changed while it was in flight ([ExplanationFenceMoved]):
 *  nothing else would, and an open Original would stay on "Checking original access…". Every ask is a
 *  fresh authorized call, and a revocation also withdraws the reader, so its late answer is dropped.
 *  Twin: iOS `askAgainPastFence`. */
internal suspend fun <T> askAgainPastFence(ask: suspend () -> T): T {
    while (true) try { return ask() } catch (_: ExplanationFenceMoved) { currentCoroutineContext().ensureActive() }
}

/** The reader's status line, and [readFailed]: the last read failed without a denial, so the reason
 *  copy is withheld. One model of who may retire a line, name for name with the iOS twin
 *  `RecordExplanationStatus` (Data/RecordExplanationAccess.swift), pinned by the same steps in
 *  RecordExplanationTest's `the reader status line has one lifetime` and iOS
 *  `testTheReaderStatusLineHasOneLifetime`:
 *  - A write clears the line when it starts ([writeStarted]). If it fails it says its own outcome,
 * whatever else moved meanwhile, unless the reader was withdrawn since it started
 *    ([withdrawnSince]; only [withdrawn], DossierMD's own answer that the record can no longer be
 *    shown, moves that): the withdrawal's own line says why. A saved copy evicted meanwhile clears the
 *    reader too, but may be another record's, so the write still says its outcome.
 *  - A discovery clears the line when it starts ([discoveryStarted]). When it lands it retires only a
 *    read failure said before it started, never a line said while it ran ([discoveryLanded]).
 *  - A poll tick that lands retires only a failed poll read's line ([pollLanded]), never a failed
 *    discovery's: both run on every refresh, and the record itself is still unchecked. A write's outcome or a
 *    notice stays, or a tick every 2 s while an explanation generates would wipe it unread.
 *  Read and written as `var error by status`, as iOS reads and writes its `error` property. */
internal class RecordExplanationStatus {
    var line by mutableStateOf<String?>(null); private set
    var readFailed by mutableStateOf(false); private set
    private var lineIsPoll = false
    /** How many lines have been said; [failedAt] is the count when [readFailed] was last set. */
    private var said = 0
    private var failedAt = 0
    private var withdrawals = 0
    /** A write's outcome or a notice about what changed. */
    fun say(line: String?) { this.line = line; lineIsPoll = false; said++ }
    /** A discovery, or a [poll] read, failed; [denied] when DossierMD itself refused it. */
    fun failedRead(line: String, denied: Boolean, poll: Boolean = false) { this.line = line; lineIsPoll = poll; readFailed = !denied; said++; failedAt = said }
    /** Returns the mark its [discoveryLanded] takes. */
    fun discoveryStarted(): Int { line = null; lineIsPoll = false; return said }
    fun discoveryLanded(since: Int) { if (failedAt <= since) readFailed = false }
    fun pollLanded() { readFailed = false; if (lineIsPoll) { line = null; lineIsPoll = false } }
    /** DossierMD answered that the record can no longer be shown. */
    fun withdrawn() { withdrawals++ }
    /** Returns the mark its [withdrawnSince] takes. */
    fun writeStarted(): Int { say(null); return withdrawals }
    fun withdrawnSince(mark: Int): Boolean = withdrawals != mark
    operator fun getValue(thisRef: Any?, property: kotlin.reflect.KProperty<*>): String? = line
    operator fun setValue(thisRef: Any?, property: kotlin.reflect.KProperty<*>, value: String?) = say(value)
}

/**
 * The reader's own chrome: [DossierScreen] + [ScreenHeader] + [BackChevron] — the same building
 * blocks [ScreenColumn] composes on every other redesigned screen — with an externally owned
 * [scroll] so the evidence sheet can save and restore the reader's scroll position (no more
 * stock `TopAppBar`).
 *
 * The ambient shell slots ([LocalScreenBelow]/[LocalScreenTrailing]/[LocalScreenBack]) are reset to null:
 * this is a full-screen `Dialog` opened from whichever screen the caller was on (Documents, Labs, a person's
 * record list, …), so without this it would silently inherit that screen's hub row, person-switcher chip or
 * shell Back — a second "Back" under the chevron that would pop the screen beneath the dialog, not close it.
 */
@Composable
private fun ReaderScaffold(
    title: String,
    onBack: () -> Unit,
    scroll: ScrollState,
    contentModifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit,
) {
    CompositionLocalProvider(LocalScreenBelow provides null, LocalScreenTrailing provides null, LocalScreenBack provides null) {
        DossierScreen(
            scrollable = false,
            header = {
                Column(Modifier.background(MaterialTheme.colorScheme.surface)) {
                    BackChevron(onBack)
                    ScreenHeader(title = title)
                }
            },
        ) {
            Column(
                contentModifier.fillMaxSize().verticalScroll(scroll),
                verticalArrangement = Arrangement.spacedBy(Space.cardGap),
                content = content,
            )
        }
    }
}

/** One full-height phone reader. Controllers survive temporary authorization checks. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun RecordExplanation(repo: DossierMDRepository, session: Session, source: SourceRef, onDismiss: () -> Unit) {
    val family = session.activeFamilyId
    val scope = rememberCoroutineScope()
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var visible by remember { mutableStateOf(lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) }
    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _, _ -> visible = lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED) }
        lifecycle.addObserver(observer); onDispose { lifecycle.removeObserver(observer) }
    }
    var activeSource by remember(source) { mutableStateOf(source) }
    // TWIN: web/src/lib/recordExplanations.ts and iOS Screens/RecordExplanation.swift explanationReadFlags.
    val coreOwner = rememberFeatureReadOwner(session, listOf("record_explanations"), activeSource, live = true)
    val documentsOwner = rememberFeatureReadOwner(session, listOf("record_explanations", "documents"), activeSource, live = true)
    val labsOwner = rememberFeatureReadOwner(session, listOf("record_explanations", "labs"), activeSource, live = true)
    fun sourceOwner(ref: SourceRef): FeatureReadOwner = when (ref.kind) {
        SourceKind.document -> documentsOwner
        SourceKind.lab_panel -> labsOwner
        else -> coreOwner
    }
    fun sourceKeys(ref: SourceRef): List<String> = when (ref.kind) {
        SourceKind.document -> listOf("record_explanations", "documents")
        SourceKind.lab_panel -> listOf("record_explanations", "labs")
        else -> listOf("record_explanations")
    }
    val primaryOwner = sourceOwner(activeSource)
    val latestPrimaryOwner by rememberUpdatedState(primaryOwner)
    var authorizedMember by remember { mutableStateOf<String?>(null) }
    var requestedId by remember { mutableStateOf<String?>(null) }
    var offlineComparison by remember { mutableStateOf<ExplanationRead?>(null) }
    var preview by remember { mutableStateOf<SourcePreviewOut?>(null) }
    var capability by remember { mutableStateOf<CapabilityOut?>(null) }
    var read by remember { mutableStateOf<ExplanationRead?>(null) }
    var explanationId by remember { mutableStateOf<String?>(null) }
    var related by remember { mutableStateOf<List<SourceSnapshot>>(emptyList()) }
    var comparator by remember { mutableStateOf<SourceSnapshot?>(null) }
    var selected by remember { mutableStateOf<Set<String>>(emptySet()) }
    var comparisonSelected by remember { mutableStateOf<Set<String>>(emptySet()) }
    var comparisonView by remember { mutableStateOf(false) }
    var parts by remember { mutableStateOf(false) }
    var compareParts by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var checking by remember { mutableStateOf(false) }
    // The status line and whether the last read could not reach DossierMD (RecordExplanationStatus).
    // Every other line is set through `error`.
    val status = remember { RecordExplanationStatus() }
    var error by status
    // Failed reads, each shown where its answer would be, with a retry — never as "none".
    var capabilityFailed by remember { mutableStateOf(false) }
    var savedFailed by remember { mutableStateOf(false) }
    var candidatesFailed by remember { mutableStateOf(false) }
    // The picker's Try again retries exactly the read that failed (twin: iOS `candidatesFailedMore`).
    var candidatesFailedMore by remember { mutableStateOf(false) }
    var relatedUnchecked by remember { mutableStateOf(false) }
    var comparisonFailed by remember { mutableStateOf<String?>(null) }
    // A failed open says nothing over a newer tap or a comparison that opened.
    var comparisonAttempt by remember { mutableStateOf(0) }
    var savedComparison by remember { mutableStateOf<ExplanationRead?>(null) }
    var savedFromCache by remember { mutableStateOf(false) }
    var retry by remember { mutableStateOf(0) }
    var readVersion by remember { mutableStateOf(0) }
    var authorizationEpoch by remember { mutableStateOf(0) }
    var selectionAtResult by remember { mutableStateOf<String?>(null) }
    var original by remember { mutableStateOf<ReaderOriginal?>(null) }
    var evidence by remember { mutableStateOf<ReaderEvidence?>(null) }
    val citationFocus = remember { mutableMapOf<String, FocusRequester>() }
    val scroll = rememberScrollState()
    var scrollBeforeEvidence by remember { mutableStateOf(0) }
    var showSaved by remember { mutableStateOf(false) }
    var savedItems by remember { mutableStateOf<List<ExplanationOut>>(emptyList()) }
    var savedCursors by remember { mutableStateOf<List<String?>>(listOf(null)) }
    var nextCursor by remember { mutableStateOf<String?>(null) }
    var savedLoading by remember { mutableStateOf(false) }
    var savingId by remember { mutableStateOf<String?>(null) }
    var picker by remember { mutableStateOf<String?>(null) }
    var candidates by remember { mutableStateOf<List<ExplanationCandidate>>(emptyList()) }
    var candidateLimit by remember { mutableStateOf(3) }
    var search by remember { mutableStateOf("") }
    var candidateOffset by remember { mutableStateOf(0) }
    var moreCandidates by remember { mutableStateOf(false) }
    LaunchedEffect(coreOwner, documentsOwner, labsOwner) {
        candidates = candidates.filter { sourceOwner(it.source).allowed }
        related = related.filter { sourceOwner(it.source).allowed }
        comparator = comparator?.takeIf { sourceOwner(it.source).allowed }
    }
    val stamp = repo.explanationScopeStamp()
    val offline = OfflineState.offline || read?.isSaved == true || offlineComparison?.isSaved == true
    val subject = read?.out?.result?.sources?.firstOrNull() ?: preview?.source
    val member = subject?.member_id ?: authorizedMember
    val members by featureLoad(session, emptyList(), family to member) { if (member == null) emptyList() else repo.api.members(family) }
    val subjectName = members?.getOrNull()?.firstOrNull { it.id == member }?.display_name ?: "Person in this family"
    val blocks = listOfNotNull(preview?.source).plus(related).flatMap { it.blocks }
    val comparisonBlocks = listOfNotNull(preview?.source, comparator).flatMap { it.blocks }
    val selectionIdentity = "$activeSource|${selected.sorted()}|${related.map { it.source }}"
    val comparisonIdentity = "$activeSource|${comparator?.source}|${comparisonSelected.sorted()}"
    val latestSelection by rememberUpdatedState(selectionIdentity)
    val latestComparison by rememberUpdatedState(comparisonIdentity)
    val generateOwner = rememberFeatureReadOwner(session,
        (listOf(activeSource) + related.map { it.source }).flatMap(::sourceKeys).distinct(), selectionIdentity, live = true)
    val compareOwner = rememberFeatureReadOwner(session,
        listOfNotNull(activeSource, comparator?.source).flatMap(::sourceKeys).distinct(), comparisonIdentity, live = true)
    val primarySelected = preview?.source?.blocks?.any { it.id in selected } == true
    val primaryCompared = preview?.source?.blocks?.any { it.id in comparisonSelected } == true
    val earlierCompared = comparator?.blocks?.any { it.id in comparisonSelected } == true

    fun originalOwner() = evidence?.out?.takeIf { it.id == original?.ownerId } ?: read?.out?.takeIf { it.id == original?.ownerId }
    fun clearOwned(id: String) {
        if (evidence?.out?.id == id) evidence = null
        if (original?.ownerId == id) original = null
    }
    fun accept(next: ExplanationRead) {
        // One still being written withdraws nothing: an Original opened beside it stays open. A stale
        // one does: its record changed, or may no longer be read.
        val writing = next.out.state != ExplanationOutState.stale && read?.out?.let { it.id == next.out.id && it.result == null } == true
        read = next
        next.out.result?.sources?.firstOrNull()?.member_id?.let { authorizedMember = it }
        if (next.out.result == null) { if (!writing) clearOwned(next.out.id) }
        else if (evidence?.out?.id == next.out.id) evidence = evidence?.copy(out = next.out)
    }
    fun invalidate() {
        authorizationEpoch++; authorizedMember = null; read = null; evidence = null; offlineComparison = null; preview = null; capability = null
        related = emptyList(); comparator = null; selected = emptySet(); comparisonSelected = emptySet()
        savedItems = emptyList(); savedCursors = listOf(null); nextCursor = null; explanationId = null; original = null; relatedUnchecked = false; comparisonFailed = null
        // Nothing was read: the saved-questions view must not say there are none. Back to the
        // record, where the Reread the error line names is. Twin: iOS invalidate().
        showSaved = false; savedFailed = false; savedFromCache = false
    }
    /** What the reader shows was built from a source DossierMD says is gone: drop it, and read
     *  whatever discovery points the reader at next afresh, even the same id. Twin: iOS `withdrawShown`. */
    fun withdrawShown() { read?.out?.id?.let(::clearOwned); read = null; explanationId = null; requestedId = null }
    /** [askAgainPastFence] until the reader moves on: a revocation moves the fence too, and withdrew the
     *  reader, so there is nothing to ask again for. Twin: iOS `askAgain`. */
    suspend fun <T> askAgain(epoch: Int, ask: suspend () -> T): T = askAgainPastFence {
        if (epoch != authorizationEpoch) throw CancellationException("The reader moved on")
        ask()
    }
    suspend fun discover() {
        val openedSource = activeSource
        val openedOwner = primaryOwner
        // Re-captured after a drop this discovery makes itself, so it carries on with the rest, the
        // earlier record and the tail. Twin: iOS discover's `expected = epoch`.
        var epoch = authorizationEpoch
        val previous = explanationId
        val previousSource = preview?.source
        val oldMember = preview?.source?.member_id ?: read?.out?.result?.sources?.firstOrNull()?.member_id
        val said = status.discoveryStarted()
        checking = true; relatedUnchecked = false; comparisonFailed = null
        try {
            val opening = if (openedOwner.allowed) openedOwner.read { askAgain(epoch) { repo.openRecordExplanation(family, openedSource) } }
            else {
                // A saved explanation has its own copy authority. Do not ask for live source
                // metadata to discover that copy, or use this branch to recover from a live denial.
                preview = null; capability = null
                val saved = repo.savedRecordExplanation(family, openedSource)
                ExplanationOpening(saved = saved, comparison = if (saved == null) repo.savedRecordComparison(family, openedSource) else null)
            }
            if (openedOwner !== latestPrimaryOwner || stamp != repo.explanationScopeStamp() || epoch != authorizationEpoch || openedSource != activeSource) return
            status.discoveryLanded(said)
            val current = opening.preview?.source
            if (current != null && oldMember != null && current.member_id != oldMember) {
                status.withdrawn(); invalidate(); error = "This record changed person. Reread to check the current record."; return
            }
            preview = opening.preview; offlineComparison = opening.comparison
            if (current != null) {
                authorizedMember = current.member_id
                if (selected.isEmpty() && previous == null && explanationWithinBudget(current.blocks)) selected = current.blocks.map { it.id }.toSet()
                for (old in related) {
                    // Only DossierMD's own answer drops a related record. The first that could not be
                    // checked stops the rest (the earlier record too): each would spend a full budget
                    // behind "Checking access…". Twin: iOS discover.
                    val next = try { sourceOwner(old.source).read { askAgain(epoch) { recheckExplanationSource(repo, family, old.source) } } } catch (e: CancellationException) { throw e } catch (_: Exception) { relatedUnchecked = true; break }
                    if (stamp != repo.explanationScopeStamp() || epoch != authorizationEpoch || openedSource != activeSource) return
                    if (next != null && next.source == old.source && next.member_id == current.member_id && next.family_id == family) related = related.map { if (it.source == old.source) next else it }
                    else {
                        // DossierMD says this one can no longer be used: drop it, say so, and check the
                        // rest, the earlier record and the saved copies too. The new epoch ends the
                        // poll, so readVersion starts it again. Twin: iOS discover.
                        related = related.filterNot { it.source == old.source }; selected = selected - old.blocks.map { it.id }.toSet(); authorizationEpoch++; epoch = authorizationEpoch; readVersion++
                        if (read?.out?.result?.sources?.any { it.source == old.source } == true) withdrawShown()
                        error = "A related record is no longer available."
                    }
                }
                if (!relatedUnchecked) comparator?.let { old ->
                    val next = try { sourceOwner(old.source).read { askAgain(epoch) { recheckExplanationSource(repo, family, old.source) } } } catch (e: CancellationException) { throw e } catch (_: Exception) { relatedUnchecked = true; return@let }
                    if (stamp != repo.explanationScopeStamp() || epoch != authorizationEpoch || openedSource != activeSource) return
                    if (next != null && next.source == old.source && next.member_id == current.member_id && next.family_id == family) comparator = next
                    else {
                        comparator = null; comparisonSelected = emptySet(); authorizationEpoch++; epoch = authorizationEpoch; readVersion++
                        if (read?.out?.result?.comparison != null) withdrawShown()
                        error = "The earlier record is no longer available."
                    }
                }
            } else if (opening.saved == null) {
                // A completed null source is a denial for new work, not for authorized history.
                if (previousSource != null || comparator != null || related.isNotEmpty() || busy) authorizationEpoch++
                related = emptyList(); comparator = null; selected = emptySet(); comparisonSelected = emptySet()
                if (original?.source == openedSource && originalOwner()?.state != ExplanationOutState.historical) original = null
                if (previousSource != null && read?.out?.state != ExplanationOutState.historical) { read?.out?.id?.let(::clearOwned); read = null }
            }
            if (stamp != repo.explanationScopeStamp() || openedSource != activeSource) return
            // What the reader points at NOW: a drop above withdrew what it showed, and it re-points at
            // the saved or latest result (twin: iOS `reading.id ?? …`).
            opening.saved?.takeIf { explanationId == null || it.out.id == explanationId }?.let { accept(it) }
            explanationId = requestedId ?: explanationId ?: opening.saved?.out?.id ?: opening.preview?.latest_result_id
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) {
            // Only DossierMD's own denial withdraws what is on screen. Any other failure keeps it, and
            // says nothing over a reader that moved on meanwhile.
            val denied = explanationDenied(e)
            if (denied) { status.withdrawn(); invalidate() } else if (epoch != authorizationEpoch) return
            status.failedRead(explanationReadFailure(e, "This record is unavailable. Try again."), denied)
        }
        finally { checking = false }
    }
    LaunchedEffect(repo) {
        repo.explanationAuthorizationChanges()?.drop(1)?.collect { invalidate(); error = "The saved explanation is no longer available. Reread to check the current record." }
    }
    LaunchedEffect(activeSource, primaryOwner, retry, RecordExplanationsRefresh.version, OfflineState.offline) { discover() }
    LaunchedEffect(primaryOwner, preview?.source?.revision, offline, retry) {
        capabilityFailed = false
        capability = if (!offline && preview?.source != null && primaryOwner.allowed) boundedRead { primaryOwner.read { repo.rawApi.explanationCapability(family) } }.getOrElse { capabilityFailed = true; null } else null
    }
    // Off composition: the saved copy is an encrypted envelope to open.
    LaunchedEffect(offline, activeSource, authorizationEpoch, RecordExplanationsRefresh.version) {
        savedComparison = null
        if (!offline) return@LaunchedEffect
        val found = repo.savedRecordComparison(family, activeSource)
        if (stamp == repo.explanationScopeStamp()) savedComparison = found
    }
    LaunchedEffect(explanationId, primaryOwner, readVersion, visible, OfflineState.offline, retry, RecordExplanationsRefresh.version) {
        val id = explanationId ?: return@LaunchedEffect
        val owner = primaryOwner
        val historical = read?.out?.state == ExplanationOutState.historical
        if (!visible || OfflineState.offline || (!owner.allowed && !historical)) return@LaunchedEffect
        val epoch = authorizationEpoch
        val start = System.currentTimeMillis()
        while (true) {
            try {
                val next = if (historical) askAgain(epoch) { repo.readRecordExplanation(family, id) }
                    else owner.read { askAgain(epoch) { repo.readRecordExplanation(family, id) } }
                if (!historical) owner.assertCurrent()
                if (stamp != repo.explanationScopeStamp() || epoch != authorizationEpoch || explanationId != id) return@LaunchedEffect
                // A landed tick retires only a failed poll read's line, never a write's outcome.
                accept(next); status.pollLanded()
                val pause = explanationPollInterval(next.out.state, System.currentTimeMillis() - start, visible, !next.isSaved && !OfflineState.offline) ?: break
                delay(pause)
            } catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                if (!historical && !owner.allowed) return@LaunchedEffect
                val denied = explanationDenied(e)
                if (denied) { read = null; clearOwned(id) } else if (epoch != authorizationEpoch) return@LaunchedEffect
                status.failedRead(explanationReadFailure(e, "This explanation is unavailable. Try again."), denied, poll = true); break
            }
        }
    }
    suspend fun loadSaved(cursors: List<String?>) {
        val person = member ?: return
        val epoch = authorizationEpoch
        savedLoading = true; savedFailed = false
        try {
            if (offline) {
                // Offline nothing was asked: none saved on this device is not "no saved questions".
                // Twin: iOS savedQuestionsNotChecked.
                val saved = repo.offlineRecordExplanationQuestions(family, person).ifEmpty { throw java.io.IOException("DossierMD is offline") }
                if (epoch != authorizationEpoch || stamp != repo.explanationScopeStamp()) return
                savedItems = saved.map { it.out }; nextCursor = null; savedFromCache = false
            } else {
                val pages = try { cursors.map { askAgain(epoch) { repo.savedRecordExplanationQuestions(family, person, it) } } }
                catch (e: Exception) {
                    // DossierMD could not be asked: the saved copies answer, as they do offline. None
                    // saved is not "none" — the failure surfaces instead. Twin: iOS loadSaved.
                    if (e is CancellationException || !explanationTransportFailure(e)) throw e
                    val saved = repo.offlineRecordExplanationQuestions(family, person).ifEmpty { throw e }
                    if (epoch != authorizationEpoch || stamp != repo.explanationScopeStamp()) return
                    savedItems = saved.map { it.out }; nextCursor = null; savedFromCache = true
                    null
                }
                if (pages != null) {
                    if (epoch != authorizationEpoch || stamp != repo.explanationScopeStamp()) return
                    savedItems = pages.flatMap { it.items }.distinctBy { it.id }; nextCursor = pages.lastOrNull()?.next_cursor; savedFromCache = false
                }
            }
            if (evidence?.fromSaved == true && savedItems.none { it.id == evidence?.out?.id }) evidence?.out?.id?.let(::clearOwned)
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) { savedItems = emptyList(); nextCursor = null; if (evidence?.fromSaved == true) evidence?.out?.id?.let(::clearOwned); savedFailed = true; savedFromCache = false }
        finally { savedLoading = false }
    }
    LaunchedEffect(showSaved, member, RecordExplanationsRefresh.version, OfflineState.offline, retry) { if (showSaved) loadSaved(savedCursors) }
    fun openEvidence(out: ExplanationOut, block: EvidenceBlock, key: String) {
        scrollBeforeEvidence = scroll.value; evidence = ReaderEvidence(out, block, key, showSaved)
    }
    fun closeEvidence() {
        val key = evidence?.key; evidence = null
        scope.launch { scroll.scrollTo(scrollBeforeEvidence); withFrameNanos { }; key?.let { citationFocus[it]?.requestFocus() } }
    }
    fun generate(mode: ExplanationCreateMode, compare: Boolean = false) {
        val owner = if (compare) compareOwner else generateOwner
        if (!owner.allowed || !session.canEdit || offline) return
        val identity = if (compare) comparisonIdentity else selectionIdentity
        val epoch = authorizationEpoch
        val primary = preview?.source ?: return
        val earlier = comparator
        if (compare && (earlier == null || earlier.member_id != primary.member_id)) return
        busy = true
        val mark = status.writeStarted()
        scope.launch {
            try {
                val result = owner.read { repo.requestRecordExplanation(family, ExplanationCreate(source = activeSource, related_sources = if (compare) listOf(earlier!!.source) else related.map { it.source }, block_ids = (if (compare) comparisonSelected else selected).sorted(), mode = mode, comparison = compare, refresh = !compare && read?.out.let { it?.result != null || it?.state == ExplanationOutState.failed })) }
                owner.assertCurrent()
                if (epoch == authorizationEpoch && identity == (if (compare) latestComparison else latestSelection) && stamp == repo.explanationScopeStamp()) {
                    read = null; evidence = null; explanationId = result.id; requestedId = result.id; selectionAtResult = identity; readVersion++
                }
            } catch (e: CancellationException) { throw e }
            // Says its own outcome whatever else moved unless the reader was withdrawn since
            // (RecordExplanationStatus). Twin: iOS generate.
            catch (e: Exception) { if (owner.allowed && !status.withdrawnSince(mark) && stamp == repo.explanationScopeStamp()) error = explanationWriteFailure(e, "Couldn't create this result. Try again.") }
            finally { busy = false }
        }
    }
    fun saveQuestion(out: ExplanationOut, index: Int, save: Boolean) {
        if (offline || !session.canEdit || savingId != null) return
        val indices = try { explanationQuestionSelection(out.result ?: return, index, save) } catch (e: IllegalArgumentException) { error = e.message; return }
        val epoch = authorizationEpoch
        savingId = out.id
        val mark = status.writeStarted()
        scope.launch {
            try {
                val confirmed = repo.saveRecordExplanationQuestions(family, out.id, indices)
                if (epoch != authorizationEpoch || stamp != repo.explanationScopeStamp()) return@launch
                if (read?.out?.id == out.id) accept(confirmed)
                if (confirmed.out.result == null) clearOwned(out.id)
                savedItems = savedItems.filterNot { it.id == out.id } + listOfNotNull(confirmed.out.takeIf { it.result?.saved_question_indices?.isNotEmpty() == true })
                if (evidence?.out?.id == out.id) evidence = evidence?.copy(out = confirmed.out)
            } catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                // Nothing to say when the reader was withdrawn since it started (an answered denial's
                // revocation, a scope change): that withdrawal's own line says why. Otherwise the write
                // says its own outcome whatever else moved meanwhile, a move to another
                // explanation included. Twin: iOS saveQuestion.
                if (status.withdrawnSince(mark) || stamp != repo.explanationScopeStamp()) return@launch
                // Only DossierMD's own answer withdraws the explanation or the saved entry. One that never
                // reached it, or that the client stopped waiting for (it may have landed), keeps what is
                // on screen.
                if (explanationDenied(e)) { clearOwned(out.id); if (read?.out?.id == out.id) read = null; savedItems = savedItems.filterNot { it.id == out.id } }
                error = explanationWriteFailure(e, "Couldn't save this question. Reread to check access.")
            }
            finally { savingId = null }
        }
    }
    fun openSaved(out: ExplanationOut) {
        val actual = out.result?.sources?.firstOrNull()?.source ?: return
        authorizationEpoch++; related = emptyList(); comparator = null; selected = emptySet(); comparisonSelected = emptySet()
        preview = null; evidence = null; read = if (offline) ExplanationRead(out, isSaved = true) else null; showSaved = false; requestedId = out.id; explanationId = out.id; activeSource = actual; readVersion++; retry++
    }
    fun openComparison(id: String) {
        comparisonFailed = null
        val attempt = ++comparisonAttempt
        if (offline && offlineComparison?.out?.id == id) accept(offlineComparison!!)
        else if (offline) {
            val epoch = authorizationEpoch
            scope.launch {
                try { askAgain(epoch) { repo.readRecordExplanation(family, id) }.let { if (epoch == authorizationEpoch) { accept(it); comparisonFailed = null; comparisonAttempt++ } } }
                catch (e: CancellationException) { throw e }
                catch (e: Exception) {
                    if (epoch != authorizationEpoch || attempt != comparisonAttempt) return@launch
                    // Only DossierMD's own denial says it is unavailable; otherwise what is on screen stays.
                    val line = explanationReadFailure(e, "This saved comparison is unavailable.")
                    if (explanationDenied(e)) { read = null; error = line } else comparisonFailed = line
                }
            }
        } else { requestedId = id; explanationId = id; read = null; readVersion++ }
    }
    suspend fun loadCandidates(more: Boolean = false) {
        if (!coreOwner.allowed) return
        val primary = preview?.source ?: return
        val epoch = authorizationEpoch
        val offset = if (more) candidateOffset else 0
        candidatesFailed = false
        val loaded = boundedRead {
            val docs = if (documentsOwner.allowed) documentsOwner.read { repo.rawApi.documents(family, primary.member_id, limit = 50, offset = offset) } else emptyList()
            val records = coreOwner.read { repo.rawApi.records(family, primary.member_id, limit = 50, offset = offset) }
            val linked = explanationLinkedSources(activeSource, docs)
            val rows = buildList {
                records.forEach { add(recordCandidate(it, SourceRef(it.id, SourceKind.record) in linked)) }
                docs.forEach { add(ExplanationCandidate(SourceRef(it.id, SourceKind.document), it.displayName, it.member_id, it.document_date, it.document_type, linked = SourceRef(it.id, SourceKind.document) in linked)) }
                if (!more) {
                    (if (labsOwner.allowed) labsOwner.read { repo.rawApi.labPanelHistory(family, primary.member_id).items } else emptyList()).forEach { add(ExplanationCandidate(SourceRef(it.id, SourceKind.lab_panel), it.panel_name, it.member_id, it.collected_on, it.panel_type)) }
                    coreOwner.read { repo.rawApi.supplements(family, primary.member_id, includeInactive = true) }.forEach { add(ExplanationCandidate(SourceRef(it.id, SourceKind.supplement), it.name, it.member_id, it.started_on, it.kind)) }
                }
            }
            Triple(docs.size, records.size, rows)
        }
        coreOwner.assertCurrent()
        val (docCount, recordCount, rows) = loaded.getOrElse { if (epoch == authorizationEpoch) { candidatesFailed = true; candidatesFailedMore = more }; return }
        if (epoch == authorizationEpoch && stamp == repo.explanationScopeStamp()) {
            candidates = explanationCandidates((if (more) candidates else emptyList()) + rows, primary)
            candidateOffset = offset + 50; moreCandidates = docCount == 50 || recordCount == 50 ||
                // A page that left private entries out can be short, or empty, without being the last.
                PrivateOmitted.pageLeftOut(family, "records", offset) || PrivateOmitted.pageLeftOut(family, "documents", offset)
        }
    }

    Dialog(onDismissRequest = onDismiss, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        ReaderScaffold(title = "Understand this record", onBack = onDismiss, scroll = scroll) {
            if (checking) MutedText("Checking access…")
            else {
                subject?.let { s ->
                    SectionCard {
                        Text(explanationTitle(s).title, style = MaterialTheme.typography.headlineSmall)
                        MutedText(subjectName)
                        MutedText(explanationDate(s))
                    }
                }
                if (read?.isSaved == true || (showSaved && (offline || savedFromCache))) MutedText(SAVED_EXPLANATION_BANNER)
                error?.let { WriteError(it) }
                SectionCard {
                    val canOpenOriginal = preview?.source != null || read?.out?.result != null
                    RowItem(
                        title = "Original",
                        subtitle = "View this record's original, unexplained fields",
                        onClick = if (canOpenOriginal) { { original = ReaderOriginal(activeSource, member, read?.out?.id) } } else null,
                        showDivider = member != null,
                    )
                    if (member != null) RowItem(
                        title = if (showSaved) "Back to record" else "Saved appointment questions",
                        subtitle = "Questions saved with this record's explanations",
                        onClick = { showSaved = !showSaved; savedCursors = listOf(null) },
                        showDivider = false,
                    )
                }
                if (showSaved) {
                    SectionCard {
                        SectionHeading("Saved appointment questions")
                        if (savedLoading) MutedText("Checking saved questions…")
                        else if (savedFailed) SectionReadError("Saved questions are unavailable.", onRetry = { retry++ })
                        else {
                            if (savedItems.isEmpty()) MutedText("No saved questions on this page.")
                            savedItems.forEach { out -> out.result?.let { result ->
                                Text(explanationTitle(result.sources.first()).title, style = MaterialTheme.typography.titleMedium); MutedText(explanationDate(result.sources.first()))
                                result.saved_question_indices.forEach { index ->
                                    val question = result.statements[index]
                                    Text(question.text); StatusTag("Saved with this explanation", Tone.MUTED)
                                    ExplanationCitations(out, question.evidence_ids, "saved:$index", citationFocus, ::openEvidence)
                                    if (session.canEdit) TextButton(enabled = !offline && !savedFromCache && savingId == null, onClick = { saveQuestion(out, index, false) }) { Text("Remove saved question") }
                                }
                                TextButton(onClick = { openSaved(out) }) { Text("Open saved explanation") }
                            } }
                            nextCursor?.let { cursor -> TextButton(onClick = { savedCursors = savedCursors + cursor; scope.launch { loadSaved(savedCursors) } }) { Text("Load more saved questions") } }
                        }
                    }
                } else {
                    val out = read?.out
                    if (out?.result != null) {
                        if (selectionAtResult != null && selectionAtResult != (if (out.result.comparison != null) comparisonIdentity else selectionIdentity)) MutedText("This result uses the previous selection.")
                        ExplanationContent(out, session.canEdit && !offline, savingId != null, citationFocus, ::openEvidence, ::saveQuestion, isDemo = session.me.is_demo)
                    } else if (out?.state in listOf(ExplanationOutState.queued, ExplanationOutState.working)) {
                        StatusTag(if (out?.state == ExplanationOutState.queued) "Queued" else "Preparing explanation…", Tone.OCHRE)
                    } else if (!status.readFailed) MutedText(explanationReasonCopy(out?.reason ?: preview?.reason))
                    if (!OfflineState.offline) TextButton(onClick = { retry++ }) { Text("Reread") }
                    preview?.latest_historical_result_id?.let { id -> TextButton(onClick = { requestedId = id; explanationId = id; read = null; readVersion++ }) { Text("View saved historical explanation") } }
                    (preview?.latest_comparison_result_id ?: savedComparison?.out?.id)?.let { id ->
                        TextButton(onClick = { openComparison(id) }) { Text("View saved comparison") }
                        comparisonFailed?.let { SectionReadError(it, onRetry = { openComparison(id) }) }
                    }
                    if (session.canEdit && preview?.source != null) {
                        SectionCard {
                            SectionHeading("Using this record")
                            TextButton(enabled = !offline && related.size < 5, onClick = { picker = "related"; candidateLimit = 3; search = ""; scope.launch { loadCandidates() } }) { Text("Add related records") }
                            related.forEach { snapshot -> TextButton(enabled = !offline, onClick = { related = related - snapshot; selected = selected - snapshot.blocks.map { it.id }.toSet() }) { Text("Remove context: ${explanationTitle(snapshot).title}") } }
                            if (relatedUnchecked) SectionReadError("Couldn't check the related records.", onRetry = { retry++ })
                            TextButton(onClick = { parts = !parts }) { Text("Choose specific parts") }
                            if (parts) blocks.forEach { block -> Row {
                                Checkbox(checked = block.id in selected, enabled = !offline, onCheckedChange = { selected = if (it) selected + block.id else selected - block.id })
                                Text(block.label + ": " + block.text)
                            } }
                            if (!primarySelected) MutedText("Choose at least one readable passage from the primary record.")
                            if (!explanationWithinBudget(blocks.filter { it.id in selected })) MutedText("Choose fewer passages (up to 24,000 characters and 256 passages).")
                            if (capability?.available == false) MutedText("A plain-language explanation isn’t available for this record yet.")
                            if (capabilityFailed) SectionReadError("Couldn't check whether a plain-language explanation is available.", onRetry = { retry++ })
                            Button(enabled = !offline && !busy && capability?.available == true && primarySelected && explanationWithinBudget(blocks.filter { it.id in selected }), onClick = { generate(ExplanationCreateMode.auto) }) { Text(if (out?.result == null) "Explain" else "Generate an updated explanation") }
                            OutlinedButton(enabled = !offline && !busy && primarySelected && explanationWithinBudget(blocks.filter { it.id in selected }), onClick = { generate(ExplanationCreateMode.basic) }) { Text("View original text and details") }
                            TextButton(enabled = !offline, onClick = { comparisonView = true; picker = "comparison"; candidateLimit = 3; search = ""; scope.launch { loadCandidates() } }) { Text("Compare with an earlier record") }
                        }
                        if (comparisonView && comparator != null) SectionCard {
                            Text("Earlier: ${explanationTitle(comparator!!).title}"); MutedText(explanationDate(comparator!!))
                            TextButton(onClick = { compareParts = !compareParts }) { Text("Choose comparison parts") }
                            if (compareParts) comparisonBlocks.forEach { block -> Row { Checkbox(checked = block.id in comparisonSelected, enabled = !offline, onCheckedChange = { comparisonSelected = if (it) comparisonSelected + block.id else comparisonSelected - block.id }); Text(block.label + ": " + block.text) } }
                            Button(enabled = !offline && !busy && primaryCompared && earlierCompared && explanationWithinBudget(comparisonBlocks.filter { it.id in comparisonSelected }), onClick = { generate(ExplanationCreateMode.basic, true) }) { Text("Compare selected records") }
                        }
                    }
                    if (session.canEdit && out != null) TextButton(enabled = !offline && !busy, onClick = {
                        val epoch = authorizationEpoch
                        val mark = status.writeStarted()
                        scope.launch {
                            // A delete that lands after the reader moved on leaves what it now shows.
                            // Twin: iOS Delete explanation's `expected == epoch` gate.
                            try {
                                repo.deleteRecordExplanation(family, out.id)
                                if (epoch == authorizationEpoch && stamp == repo.explanationScopeStamp()) { read = null; clearOwned(out.id); explanationId = null; requestedId = null; retry++ }
                            }
                            catch (e: CancellationException) { throw e }
                            // Says its own outcome whatever else moved (a timed-out delete may have
                            // landed) unless the reader was withdrawn since. Twin: iOS Delete explanation.
                            catch (e: Exception) { if (!status.withdrawnSince(mark) && stamp == repo.explanationScopeStamp()) error = explanationWriteFailure(e, "Couldn't delete this explanation.") }
                        }
                    }) { Text("Delete explanation") }
                }
            }
        }
    }
    if (picker != null) AlertDialog(onDismissRequest = { picker = null }, title = { Text(if (picker == "comparison") "Choose an earlier record" else "Add related records") }, text = {
        Column(Modifier.verticalScroll(rememberScrollState())) {
            OutlinedTextField(value = search, onValueChange = { search = it }, label = { Text("Search loaded records") })
            if (candidatesFailed) SectionReadError("Couldn't load related records.", onRetry = { scope.launch { loadCandidates(candidatesFailedMore) } })
            val shown = candidates.filter { sourceOwner(it.source).allowed && it.title.contains(search, ignoreCase = true) && (picker == "comparison" || it.source !in related.map { s -> s.source }) }
            val shownLimited = shown.take(candidateLimit)
            shownLimited.forEachIndexed { index, candidate ->
                RowItem(
                    title = candidate.title,
                    subtitle = listOfNotNull(candidate.dateLabel ?: explanationDate(candidate.date, candidate.approximate), preview?.source?.let { explanationCandidateReason(candidate, it) }).joinToString(" · "),
                    showDivider = index != shownLimited.lastIndex,
                    onClick = {
                        val sourceRead = sourceOwner(candidate.source)
                        if (!sourceRead.allowed) return@RowItem
                        val comparing = picker == "comparison"; picker = null
                        val epoch = authorizationEpoch
                        scope.launch {
                            try {
                                val snapshot = sourceRead.read { askAgain(epoch) { recheckExplanationSource(repo, family, candidate.source) } }
                                if (epoch != authorizationEpoch || stamp != repo.explanationScopeStamp()) return@launch
                                if (snapshot == null || snapshot.member_id != preview?.source?.member_id || snapshot.family_id != family) { error = "This related record is unavailable."; return@launch }
                                if (comparing) { comparator = snapshot; comparisonSelected = (preview!!.source!!.blocks + snapshot.blocks).map { it.id }.toSet() }
                                else if (related.size < 5 && related.none { it.source == snapshot.source }) { related = related + snapshot; selected = selected + snapshot.blocks.map { it.id } }
                            } catch (e: CancellationException) { throw e }
                            catch (e: Exception) { if (epoch == authorizationEpoch) error = if (OfflinePolicy.isUnreachable(e)) EXPLANATION_UNREACHABLE else "Couldn't check this related record. Try again." }
                        }
                    },
                )
            }
            if (shown.size > candidateLimit) TextButton(onClick = { candidateLimit += 10 }) { Text("Show more") }
            if (moreCandidates) TextButton(onClick = { scope.launch { loadCandidates(true) } }) { Text("Load more records") }
        }
    }, confirmButton = { TextButton(onClick = { picker = null }) { Text("Close") } })
    val activeEvidence = evidence
    if (activeEvidence != null && original == null) ModalBottomSheet(onDismissRequest = ::closeEvidence) {
        Column(Modifier.verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(onClick = ::closeEvidence) { Text("Back to citation") }
            if (checking || (activeEvidence.fromSaved && savedLoading) || savingId == activeEvidence.out.id) MutedText("Checking access…")
            else {
                activeEvidence.out.result?.sources?.firstOrNull { it.source == activeEvidence.block.source }?.let { Text(explanationTitle(it).title); MutedText(explanationDate(it)) }
                Text(activeEvidence.block.text)
                TextButton(onClick = { original = ReaderOriginal(activeEvidence.block.source, activeEvidence.out.result?.sources?.firstOrNull()?.member_id, activeEvidence.out.id) }) { Text("Open original") }
            }
        }
    }
    original?.let { opened ->
        val originalSource = opened.source
        val originalReadOwner = sourceOwner(originalSource)
        val originalScroll = rememberScrollState()
        val requestKey = listOf(opened, retry, RecordExplanationsRefresh.version, OfflineState.offline, authorizationEpoch)
        val saved = offline || originalOwner()?.state == ExplanationOutState.historical
        // Reset only request state; the dialog and the last visible position survive overlapping checks.
        val current = if (saved) null else key(requestKey) {
            val response by featureLoad(session, sourceKeys(originalSource), requestKey) {
                sourceOwner(originalSource).read { askAgainPastFence { recheckExplanationSource(repo, family, originalSource) } }
            }
            response
        }
        val snapshot = current?.getOrNull()
        // A check that could not ask DossierMD is a failed read with a retry, never a denial.
        val unchecked = current?.isFailure == true
        val allowed = saved || (snapshot != null && snapshot.source == originalSource && snapshot.family_id == family && snapshot.member_id == opened.member)
        val pending = checking || (evidence?.fromSaved == true && savedLoading) || (savingId != null && savingId == opened.ownerId) || (!saved && current == null)
        val returnPosition = remember(opened) { OriginalReturnPosition() }
        DisposableEffect(requestKey, pending) {
            // Capture before the mask shrinks layout, never from a later already-masked/clamped frame.
            // An effect, not a remember: it runs once the composition is applied (still ahead of that
            // frame's layout), so a discarded composition cannot leave a stale offset behind.
            if (returnPosition.offset == null) returnPosition.offset = originalScroll.value
            onDispose { }
        }
        LaunchedEffect(requestKey, current, pending, saved) {
            if (current != null && !allowed && !unchecked) {
                authorizationEpoch++; original = null; evidence = null
                if (comparator?.source == originalSource) { comparator = null; comparisonSelected = emptySet() }
                if (read?.out?.result?.sources?.any { it.source == originalSource } == true) read = null
            } else if (allowed && !pending) {
                withFrameNanos { }
                originalScroll.scrollTo(returnPosition.offset ?: originalScroll.value)
                returnPosition.offset = null
            }
        }
        Dialog(onDismissRequest = { original = null }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
            ReaderScaffold(title = "Original record", onBack = { original = null }, scroll = originalScroll, contentModifier = Modifier.testTag("record-original")) {
                // Kept alongside the header's own back chevron: this exact control is what the
                // read-state suite asserts survives every path back out of the original.
                TextButton(onClick = { original = null }) { Text("Back to reader") }
                if (pending) MutedText("Checking original access…")
                else if (saved || unchecked) {
                    // DossierMD could not be asked: not a denial, so the saved passages stand in. Twin: iOS showUnchecked.
                    SectionCard {
                        if (unchecked) SectionReadError(EXPLANATION_UNREACHABLE, onRetry = { if (originalReadOwner.allowed) retry++ })
                        MutedText("Saved selected passages — not a current complete original")
                        if (originalSource.kind == SourceKind.document) MutedText("The original file is not saved in the offline vault.")
                        originalOwner()?.result?.sources?.firstOrNull { it.source == originalSource }?.blocks?.forEach { Text(it.text) }
                    }
                } else {
                    if (!allowed) MutedText("The original fields are unavailable.")
                    else {
                        if (originalSource.kind == SourceKind.document) {
                            val document = key(requestKey) {
                                val response by featureLoad(session, sourceKeys(originalSource), requestKey) { repo.api.document(family, originalSource.id) }
                                response
                            }
                            SectionCard {
                                SectionHeading("Open the original file")
                                if (document?.isFailure == true) { MutedText("Original file unavailable. Try again."); TextButton(onClick = { if (originalReadOwner.allowed) retry++ }) { Text("Retry original file") } }
                                document?.getOrNull()?.let { DocumentRow(repo, family, it, editable = false, imagingViewer = session.flag("imaging_viewer")) }
                            }
                            SectionCard {
                                SectionHeading("Read extracted text")
                                snapshot!!.blocks.forEach { block -> explanationFacts(snapshot, block).forEach { (label, value) -> Text(label); MutedText(value) } }
                            }
                        } else SectionCard {
                            SectionHeading("Current record details")
                            snapshot!!.blocks.forEach { block -> explanationFacts(snapshot, block).forEach { (label, value) -> Text(label); MutedText(value) } }
                        }
                    }
                }
            }
        }
    }
}
