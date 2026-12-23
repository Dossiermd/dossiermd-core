package com.dossiermd.ui

import androidx.compose.foundation.layout.Row
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.produceState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineReplay
import com.dossiermd.data.offline.ReplayTrigger
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Retry / Discard for a queued write the server REFUSED, for any kind.
 *
 * `applyReplayResponse` retains a rejected entry instead of deleting it (see the comment there),
 * which is the right call — the queue is the only copy of that medical fact. But retaining it
 * without an affordance just moves the problem: a permanently-refused entry (a 403 after a role
 * downgrade, a 404 because the member was deleted elsewhere) would become a "Needs review" row
 * the user can look at forever and never clear. This is the way out, and it has to exist
 * wherever a refused row is drawn.
 *
 * Retry clears `failureStatus`, which makes `OfflineQueue.peek` see the entry again, and kicks
 * the replay worker. Discard is confirmed, because the entry has never reached the record and
 * deleting it is the one irreversible thing a user can do to their own captured data.
 *
 * Generalises the workout-only pair in [PendingWorkouts]; that screen keeps its own copy because
 * it also renders the whole workout body for review.
 */
@Composable
internal fun RefusedEntryActions(
    queue: OfflineQueue?,
    idempotencyKey: String,
    failureStatus: Int?,
    /** What the confirmation calls the thing — "reading", "day", "dose". */
    noun: String,
    editable: Boolean = true,
) {
    if (queue == null || failureStatus == null || !editable) return
    val revision by queue.revision.collectAsState()
    val current by produceState<OfflineQueue.PendingWrite?>(null, queue, idempotencyKey, revision) {
        value = withContext(Dispatchers.IO) { queue.snapshot().firstOrNull { it.idempotencyKey == idempotencyKey } }
    }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var confirmDiscard by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    Row {
        // TWIN: iOS RefusedCaptureReceipt. The shell owns measurement Retry, including
        // document-review and timeline rows; keep their local Discard action.
        // A journal save refused for a changed day would be refused again: the journal asks which to keep.
        if (current?.let { it.kind != "measurement" && !isJournalConflict(it) } == true) TextButton(
            enabled = current?.let { it.retryBlockedReason == null && it.confirmedId == null } == true, onClick = {
            scope.launch {
                runCatching {
                    // Off the UI thread: a queue mutation re-seals the whole file with AES-GCM
                    // and fsyncs it (the SupplementsScreen / EntryFeedState precedent).
                    withContext(Dispatchers.IO) {
                        val live = queue.snapshot().firstOrNull { it.idempotencyKey == idempotencyKey }
                        if (live == null || live.retryBlockedReason != null) return@withContext
                        queue.setFailure(idempotencyKey, null)
                        if (queue.prepareForSend(idempotencyKey, queue.retryClock.wallMs()) == null) return@withContext
                        // USER_RETRY, not the default: a tap must not be swallowed by the replay
                        // instance already sitting in WorkManager's backoff.
                        OfflineReplay.schedule(context, ReplayTrigger.USER_RETRY)
                    }
                }.onFailure { error = "Could not retry this $noun. Please try again." }
            }
        }) { Text("Retry sync") }
        TextButton(onClick = { confirmDiscard = true }) { Text("Discard") }
    }
    error?.let { MutedText(it) }

    if (confirmDiscard) {
        com.dossiermd.ui.design.ConfirmDialog(
            title = "Discard this $noun?",
            body = "This removes the copy on this device. It may already be in your saved history.",
            confirmLabel = "Discard",
            destructive = true,
            onConfirm = {
                confirmDiscard = false
                scope.launch {
                    runCatching { withContext(Dispatchers.IO) { queue.remove(idempotencyKey) } }
                        .onFailure { error = "Could not discard this $noun. Please try again." }
                }
            },
            onDismiss = { confirmDiscard = false },
        )
    }
}
