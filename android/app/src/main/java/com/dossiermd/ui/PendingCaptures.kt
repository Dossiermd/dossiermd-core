package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.FoodHistoryRead
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.isMissingFrom
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.Dispatchers
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.liveRegion
import com.dossiermd.ui.design.TextButton

// TWIN: iOS UI/PendingCaptures.swift.
internal const val CAPTURE_RECEIPT = "Saved — will sync"
// TWIN: iOS MEASUREMENT_CAPTURE_RECEIPT;.
internal const val MEASUREMENT_CAPTURE_RECEIPT = "Saved on this device — waiting to sync."

/** Shell-lifetime measurement receipts, scoped to the original capture rather than the selected person.
 * TWIN: iOS CaptureFeedback / MeasurementCaptureReceipt. The queue retains the recovery action. */
@Composable
internal fun CaptureFeedback(repo: DossierMDRepository, writes: List<OfflineQueue.PendingWrite>,
    familyId: String, members: List<com.dossiermd.data.MemberDto> = emptyList(),
) {
    val queue = repo.offlineQueue() ?: return
    val visible = writes.filter { it.familyId == familyId && it.kind == "measurement" &&
        (it.confirmedId == null || queue.awaitingHistory(it.idempotencyKey)) }
    if (visible.isEmpty()) return
    // TWIN: iOS CaptureFeedback. A backlog/long note must leave the current route reachable.
    Column(Modifier.heightIn(max = 240.dp).verticalScroll(rememberScrollState()).testTag("measurement-capture-feedback")) {
    visible.forEach { write ->
        key(queue, write.idempotencyKey) {
            val body = remember(write.sentBodyJson) { runCatching {
                AppGson.fromJson(write.sentBodyJson, com.dossiermd.data.MeasurementCreate::class.java)
            }.getOrNull() }
            val context = androidx.compose.ui.platform.LocalContext.current
            val scope = rememberCoroutineScope()
            val generation = remember { repo.tokens.formEpoch.value }
            var busy by remember { mutableStateOf(false) }
            var actionError by remember { mutableStateOf<String?>(null) }
            var reviewed by remember { mutableStateOf(false) }
            val canRetry = write.retryBlockedReason == null && write.confirmedId == null &&
                write.failureStatus !in listOf(401, 403, 404, 409)
            val retry: () -> Unit = {
                if (!busy && canRetry) {
                    busy = true
                    scope.launch {
                        try {
                            withContext(Dispatchers.IO) {
                                if (repo.offlineQueue() !== queue || repo.tokens.formEpoch.value != generation) return@withContext
                                val live = queue.snapshot().firstOrNull { it.idempotencyKey == write.idempotencyKey } ?: return@withContext
                                if (live.retryBlockedReason != null || live.failureStatus in listOf(401, 403, 404, 409)) return@withContext
                                if (live.failureStatus != null) queue.setFailure(live.idempotencyKey, null)
                                if (queue.prepareForSend(live.idempotencyKey, queue.retryClock.wallMs()) == null) return@withContext
                                if (repo.offlineQueue() !== queue || repo.tokens.formEpoch.value != generation) return@withContext
                                OfflineState.retry()
                                com.dossiermd.data.offline.OfflineReplay.schedule(context, com.dossiermd.data.offline.ReplayTrigger.USER_RETRY)
                            }
                        } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
                        } catch (_: Exception) {
                            if (repo.offlineQueue() === queue && repo.tokens.formEpoch.value == generation)
                                actionError = "Could not retry this reading. Please try again."
                        } finally { busy = false }
                    }
                }
            }
            Column {
                if (body != null) {
                    val person = members.firstOrNull { it.id == body.member_id }?.display_name ?: "Original person"
                    MutedText("$person · ${prettyMetric(body.metric_type, body.custom_metric)}")
                    // Twin: iOS UI/PendingCaptures.swift. A unitless reading or one without a time drops that
                    // part instead of leaving a stray space or a trailing " · ".
                    val reading = listOfNotNull("${body.value}${body.value2?.let { " / $it" }.orEmpty()}", body.unit?.takeIf { it.isNotBlank() })
                        .joinToString(" ")
                    MutedText(listOfNotNull(reading, body.measured_at?.let(::fmtDateTime)).joinToString(" · "))
                    body.notes?.let { MutedText(it) }
                }
                val refusal = when {
                    write.retryBlockedReason != null -> null // The shell's single parked notice owns the warning.
                    write.failureStatus in listOf(404, 409) -> KEYED_WRITE_SPENT
                    write.failureStatus != null -> write.failureBody?.let(::serverDetail)
                        ?: "DossierMD refused to save this reading. Your copy is still on this device."
                    else -> null
                }
                if (write.failureStatus != null) Text("Needs review")
                if (write.retryBlockedReason != null) MutedText("Reading · Check your saved history")
                else if (refusal == null && actionError == null) Text(
                    if (write.confirmedId != null) "Saved" else MEASUREMENT_CAPTURE_RECEIPT,
                    modifier = Modifier.semantics { liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite },
                )
                FormActionMessage(error = actionError ?: refusal, onRetry = if (canRetry) retry else null,
                    retryEnabled = !busy, retryLabel = "Retry sync")
                if (write.retryBlockedReason == null && write.failureStatus in listOf(404, 409)) {
                    if (reviewed) MutedText("Starting a new entry could create a duplicate if the earlier save completed.")
                    else TextButton(onClick = { reviewed = true }, modifier = Modifier.heightIn(min = 48.dp)) {
                        Text("I've checked saved history")
                    }
                }
            }
        }
    }
    }
}
internal fun captureReceipt(outcome: com.dossiermd.data.QuickLogOutcome?): String? = when (outcome) {
    com.dossiermd.data.QuickLogOutcome.CAPTURED -> CAPTURE_RECEIPT
    com.dossiermd.data.QuickLogOutcome.SAVED_OFFLINE -> OFFLINE_RECEIPT
    else -> null
}

@Composable
internal fun CaptureRefusalNotice(writes: List<OfflineQueue.PendingWrite>, familyId: String, kinds: Set<String>) {
    val refused = writes.filter { it.familyId == familyId && it.kind in kinds && it.failureStatus != null }
    if (refused.isNotEmpty()) MutedText("${refused.size} saved ${if (refused.size == 1) "entry needs" else "entries need"} review; DossierMD refused to sync (${refused.map { it.failureStatus }.distinct().joinToString(", ")}).")
}

/** TWIN: iOS ParkedCaptureNotice. Review acknowledges the warning, never the capture; only a
 *  confirmed Discard removes an entry. */
@Composable
internal fun ParkedCaptureNotice(queue: OfflineQueue?, writes: List<OfflineQueue.PendingWrite>, familyId: String) {
    val parked = writes.filter { it.familyId == familyId && it.confirmedId == null && it.retryBlockedReason != null }
    if (parked.isEmpty()) return
    val keys = parked.map { it.idempotencyKey }.toSet()
    var expanded by remember(keys) { mutableStateOf(false) }
    var reviewed by remember(keys) { mutableStateOf(false) }
    var discarding by remember(keys) { mutableStateOf<OfflineQueue.PendingWrite?>(null) }
    var discardError by remember(keys) { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    Column {
        FormActionMessage(error = "This attempt is too old to retry safely. Check your saved history before starting a new entry.")
        TextButton(onClick = { expanded = !expanded }, modifier = Modifier.heightIn(min = 48.dp)) {
            Text("${parked.size} saved ${if (parked.size == 1) "entry needs" else "entries need"} history review")
        }
        // Bounded like CaptureFeedback: a long list must leave the page below reachable.
        if (expanded) Column(Modifier.heightIn(max = 240.dp).verticalScroll(rememberScrollState())) { parked.forEach { write ->
            val date = if (write.retryBlockedReason == "clock") "Capture time unavailable" else fmtInstant(write.capturedAtEpochMs)
            val label = "${write.kind.replace('_', ' ').replaceFirstChar { it.uppercase() }} · $date"
            MutedText(label)
            if (queue != null) TextButton(onClick = { discarding = write },
                modifier = Modifier.heightIn(min = 48.dp).semantics { contentDescription = "Discard $label" }) { Text("Discard") }
        } }
        discardError?.let { MutedText(it) }
        if (!reviewed) TextButton(onClick = { reviewed = true }, modifier = Modifier.heightIn(min = 48.dp)) { Text("I've checked saved history") }
        else MutedText("Starting a new entry could create a duplicate if the earlier save completed.")
    }
    discarding?.let { write ->
        val noun = write.kind.replace('_', ' ')
        com.dossiermd.ui.design.ConfirmDialog(
            title = "Discard this $noun?",
            body = "This removes the copy on this device. It may already be in your saved history.",
            confirmLabel = "Discard",
            destructive = true,
            onConfirm = {
                discarding = null
                scope.launch {
                    try { withContext(Dispatchers.IO) { queue?.remove(write.idempotencyKey) }
                    } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
                    } catch (_: Exception) { discardError = "Could not discard this $noun. Please try again." }
                }
            },
            onDismiss = { discarding = null },
        )
    }
}

internal data class CaptureRead(val writes: List<OfflineQueue.PendingWrite>, val ready: Boolean)
internal fun captureRead(queue: OfflineQueue?, observed: List<OfflineQueue.PendingWrite>?): CaptureRead {
    val current = queue?.openedProjection() ?: observed
    return CaptureRead(current.orEmpty(), ready = queue == null || current != null)
}

/** Read-only durable capture/confirmation handoff. TWIN: iOS UI/PendingCaptures.swift. */
@Composable
internal fun rememberPendingCaptures(repo: DossierMDRepository, familyId: String, userId: String): CaptureRead {
    val queue = remember(repo, familyId, userId) { repo.offlineQueue() }
    val revision by remember(queue) { queue?.revision ?: MutableStateFlow(0L) }.collectAsState()
    var rows by remember(queue) { mutableStateOf<List<OfflineQueue.PendingWrite>?>(null) }
    LaunchedEffect(queue, revision) {
        rows = readQueueOrKeep(queue, current = rows, default = null) { it.projectionSnapshot() }
    }
    // A GET may land before the revision observer. This memory-only view closes that gap;
    // an unopened queue is still decoded on IO above, never by this render.
    return captureRead(queue, rows)
}

/** TWIN: iOS PendingCaptures.swift `FOOD_WAITING`. */
internal const val FOOD_WAITING = "Food waiting to sync isn't included here yet."

/** Whether [read] leaves out food or a saved meal captured for a day in [days]. TWIN: iOS foodWaiting. */
internal fun foodWaiting(writes: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String, days: ClosedRange<String>, read: FoodHistoryRead?): Boolean {
    val waiting = writes.filter { (it.willReplay || it.confirmedId != null) && it.isMissingFrom(read) }
    return queuedFoodEntries(waiting, familyId, memberId).any { it.body.logged_on in days } ||
        queuedMealPresetLogs(waiting, familyId, memberId).any { it.body.logged_on in days }
}

/** Read again only after the capture has its server identity, preserving the prior baseline. */
@Composable
internal fun OnCaptureConfirmed(writes: List<OfflineQueue.PendingWrite>, familyId: String, kinds: Set<String>, onConfirmed: () -> Unit) {
    val confirmed = writes.filter { it.familyId == familyId && it.kind in kinds && it.confirmedId != null }.map { it.idempotencyKey }.toSet()
    val seen = remember(familyId, kinds) { mutableSetOf<String>() }
    val callback by rememberUpdatedState(onConfirmed)
    LaunchedEffect(confirmed) {
        if ((confirmed - seen).isNotEmpty()) { seen.addAll(confirmed); callback() }
    }
}

/** Persistent receipt for a server refusal after durable capture. TWIN: iOS RefusedCaptureReceipt. */
@Composable
internal fun RefusedCaptureReceipt(
    repo: DossierMDRepository, write: OfflineQueue.PendingWrite, title: String, noun: String,
    reviewLabel: String? = null, onReview: (() -> Unit)? = null,
) {
    androidx.compose.foundation.layout.Column {
        androidx.compose.material3.Text(title, modifier = androidx.compose.ui.Modifier.semantics {
            liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite
        })
        MutedText(write.failureBody?.let(::serverDetail)
            ?: "DossierMD refused to save this $noun. Your copy is still on this device.")
        if (reviewLabel != null && onReview != null) {
            com.dossiermd.ui.design.TextButton(onClick = onReview) { androidx.compose.material3.Text(reviewLabel) }
        }
        RefusedEntryActions(repo.offlineQueue(), write.idempotencyKey, write.failureStatus, noun)
    }
}

// TWIN: iOS UI/PendingCaptures.swift. Derive status by key so an old ACK cannot label a newer
// capture Saved, and an ACK before the form callback cannot reinstall Saved — will sync.
internal data class CaptureReceipt(val key: String, val outcome: com.dossiermd.data.QuickLogOutcome) {
    fun text(writes: List<OfflineQueue.PendingWrite>): String? {
        val write = writes.firstOrNull { it.idempotencyKey == key }
        return when {
            write == null && outcome != com.dossiermd.data.QuickLogOutcome.SYNCED -> null
            write?.failureStatus != null || write?.retryBlockedReason != null -> null
            write?.confirmedId != null -> "Saved"
            else -> captureReceipt(outcome) ?: "Saved"
        }
    }
}
internal suspend fun captureWithReceipt(notificationId: String? = null, write: suspend () -> com.dossiermd.data.QuickLogOutcome): CaptureReceipt {
    // Inside the canonical keyed runner the attempt's own identity (key, frozen bytes, owner)
    // already travels in the context; a fresh key here would turn Retry into a second entry.
    kotlinx.coroutines.currentCoroutineContext()[com.dossiermd.data.offline.CaptureIdentity]?.let { attempt ->
        if (notificationId == null || attempt.notificationId == notificationId) return CaptureReceipt(attempt.idempotencyKey, write())
        // A reminder's id rides the same attempt, so the reminder is marked once it is confirmed.
        val withReminder = com.dossiermd.data.offline.CaptureIdentity(attempt.idempotencyKey, notificationId,
            attempt.sourceDocumentId, attempt.capturedAtEpochMs, attempt.ownerGeneration, attempt.frozenBodyJson,
            attempt.userId, attempt.familyId, attempt.endpoint)
        return CaptureReceipt(attempt.idempotencyKey, kotlinx.coroutines.withContext(withReminder) { write() })
    }
    val key = java.util.UUID.randomUUID().toString()
    return CaptureReceipt(key, kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(key, notificationId)) { write() })
}

@Composable
internal fun RefusedIntakeReceipts(repo: DossierMDRepository, writes: List<OfflineQueue.PendingWrite>,
    regimens: List<com.dossiermd.data.SupplementOut>, familyId: String, memberId: String?) {
    writes.filter { write -> write.familyId == familyId && write.kind == "supplement_intake" && write.failureStatus != null &&
        regimens.any { (memberId == null || it.member_id == memberId) && write.pathSuffix == "supplements/${it.id}/log" }
    }.forEach { write ->
        val name = regimens.first { write.pathSuffix == "supplements/${it.id}/log" }.name
        RefusedCaptureReceipt(repo, write, "Dose refused: $name", "dose")
    }
}

/** TWIN: iOS recaptureReviewed. Corrected content is captured before removing its refused copy;
 * an unchanged retry retains the original immutable payload/key. */
internal suspend fun recaptureReviewed(repo: DossierMDRepository, previous: OfflineQueue.PendingWrite?,
    body: Any, sourceDocumentId: String? = previous?.sourceDocumentId,
    write: suspend (idempotencyKey: String) -> com.dossiermd.data.QuickLogOutcome): CaptureReceipt {
    val queue = repo.offlineQueue()
    val unchanged = previous != null && AppGson.toJson(body) == previous.bodyJson
    val key = if (unchanged) previous!!.idempotencyKey else java.util.UUID.randomUUID().toString()
    suspend fun dropRefused() {
        if (previous == null || queue == null || repo.offlineQueue() !== queue) return
        if (previous.idempotencyKey != key) {
            kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable + kotlinx.coroutines.Dispatchers.IO) { queue.remove(previous.idempotencyKey) }
        }
        repo.scheduleUserRetry()
    }
    val receipt = try {
        CaptureReceipt(key, kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(key, sourceDocumentId = sourceDocumentId)) { write(key) })
    } catch (e: Throwable) {
        // The corrected copy may already be durably queued when the write throws afterwards;
        // leaving the refused one beside it would replay the same entry twice.
        val queued = key != previous?.idempotencyKey && queue != null &&
            kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable + kotlinx.coroutines.Dispatchers.IO) { runCatching { queue.snapshot() }.getOrNull() }
                ?.any { it.idempotencyKey == key } == true
        if (queued) dropRefused()
        throw e
    }
    dropRefused()
    return receipt
}

/** A reviewed capture's stored body as its DTO, to reopen its editor. */
internal inline fun <reified T> OfflineQueue.PendingWrite.decodedBody(): T = AppGson.fromJson(bodyJson, T::class.java)

/** Canonical-form twin of [recaptureReviewed]: the keyed runner's CaptureIdentity already carries
 *  this NEW intent's key and frozen bytes, so nothing is re-keyed here. Once the replacement is
 *  durably captured (or a write after capture throws), the reviewed, refused original is removed.
 *  TWIN: iOS replaceReviewed. */
internal suspend fun replaceReviewed(repo: DossierMDRepository, refused: OfflineQueue.PendingWrite?,
    write: suspend () -> com.dossiermd.data.QuickLogOutcome): com.dossiermd.data.QuickLogOutcome {
    val key = kotlinx.coroutines.currentCoroutineContext()[com.dossiermd.data.offline.CaptureIdentity]?.idempotencyKey
    val queue = repo.offlineQueue()
    suspend fun dropRefused() {
        if (refused == null || queue == null || repo.offlineQueue() !== queue) return
        if (refused.idempotencyKey != key) {
            kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable + kotlinx.coroutines.Dispatchers.IO) { queue.remove(refused.idempotencyKey) }
        }
        repo.scheduleUserRetry()
    }
    val outcome = try { write() } catch (e: Throwable) {
        val queued = refused != null && key != null && queue != null &&
            kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable + kotlinx.coroutines.Dispatchers.IO) { runCatching { queue.snapshot() }.getOrNull() }
                ?.any { it.idempotencyKey == key } == true
        if (queued) dropRefused()
        throw e
    }
    dropRefused()
    return outcome
}
