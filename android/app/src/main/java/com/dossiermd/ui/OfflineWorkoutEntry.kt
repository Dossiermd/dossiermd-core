package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.WorkoutSessionCreate
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineReplay
import com.dossiermd.data.offline.ReplayTrigger
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Create-only offline adapter: the canonical editor, never partial-history analytics.
 *
 * The caller decides when this is shown by reading [OfflineState.offline] live, so there is no
 * "Show history" button here any more — coming back online restores the full hub by itself, and
 * this screen stays mounted (keyed on the person) while a capture is in progress.
 */
@Composable
internal fun OfflineWorkoutEntry(
    repo: DossierMDRepository,
    session: Session,
    memberId: String,
    view: String,
    quickAddRequest: Boolean = false,
    onQuickAddResolved: (QuickAddResolution) -> Unit,
) {
    val context = LocalContext.current
    var open by rememberSaveable { mutableStateOf(false) }
    var refresh by remember { mutableStateOf(0) }
    val draftResult by load(listOf(session.activeFamilyId, memberId, refresh)) { WorkoutDraftStore.load(context) }
    val draft = draftResult?.getOrNull()?.takeIf { it.familyId == session.activeFamilyId && it.memberId == memberId &&
        (it.ownerUserId == null || it.ownerUserId == session.me.id) }
    val editable = canEdit(session)
    // The intent was taken out of PendingAdd by the caller, above its gates.
    LaunchedEffect(quickAddRequest, draftResult) {
        val resolvedDraft = draftResult
        if (quickAddRequest && resolvedDraft != null) {
            if (editable && resolvedDraft.isSuccess) {
                open = true
                onQuickAddResolved(QuickAddResolution.Opened)
            } else onQuickAddResolved(QuickAddResolution.Declined)
        }
    }
    ScreenColumn("Exercise", eyebrow = "Track · Exercise") {
        MutedText("Workout history and analytics need a connection.")
        if (editable) Button(onClick = { open = true }, enabled = draftResult != null) {
            Text(if (draft == null) "Log workout" else "Resume workout")
        }
        PendingWorkouts(repo, session.activeFamilyId, memberId, editable)
    }
    if (open && draftResult != null && editable) {
        WorkoutEditorDialog(repo, session.activeFamilyId, memberId, draft?.day ?: today(), null, emptyList(),
            prefillActivity = defaultActivityForView(view), live = draft?.live ?: false, initialDraft = draft,
            onDismiss = { open = false; refresh++ }, onSaved = { open = false; refresh++ }, historyAvailable = false)
    }
}

/** Queue receipts stay separate from authoritative history and remain visible without notifications. */
@Composable
internal fun PendingWorkouts(repo: DossierMDRepository, familyId: String, memberId: String, editable: Boolean) {
    val queue = repo.offlineQueue() ?: return
    val revision by queue.revision.collectAsState()
    // Reading the queue is a file read + a GCM open, and decoding every body is Gson — off the
    // UI thread, like every other queue reader (EntryFeedState, SupplementsScreen).
    val rows by load(listOf(queue, familyId, memberId, revision)) {
        withContext(Dispatchers.IO) {
            queue.snapshot().filter { it.kind == "workout" && it.familyId == familyId }.mapNotNull { entry ->
                runCatching { AppGson.fromJson(entry.bodyJson, WorkoutSessionCreate::class.java) }.getOrNull()
                    ?.takeIf { it.member_id == memberId }?.let { entry to it }
            }
        }
    }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var error by remember { mutableStateOf<String?>(null) }
    var discard by remember { mutableStateOf<OfflineQueue.PendingWrite?>(null) }
    // Every mutation re-seals the whole queue file with AES-GCM and fsyncs it — never on the UI
    // thread (the SupplementsScreen / EntryFeedState precedent).
    fun change(action: suspend () -> Unit) { scope.launch {
        runCatching { withContext(Dispatchers.IO) { action() } }
            .onFailure { error = "Could not update saved workout. Please retry." }
    } }
    // Read-safe: a queue on this device; the card hides itself.
    val queued = rows?.getOrNull().orEmpty()
    if (queued.isEmpty()) return
    // The queued-entry vocabulary is the app's, not this screen's: an ochre "Queued" row while it
    // waits, clay "Needs review" once the server refused it — the same two tags and tones the
    // All-entries feed draws for every other queued write.
    SectionCard("Saved on this device") {
        queued.forEach { (entry, body) ->
            key(entry.idempotencyKey) {
                var review by remember { mutableStateOf(false) }
                val blocked = entry.retryBlockedReason != null
                val failed = entry.failureStatus != null || blocked
                RowItem(
                    body.title ?: "Workout",
                    listOf(
                        fmtDate(body.performed_on),
                        if (blocked) "Saved on this device · check your saved history"
                        else if (failed) "Could not sync (${entry.failureStatus}) · saved on this device"
                        else "Saved on this device · awaiting sync",
                    ).filter { it.isNotBlank() }.joinToString(" · "),
                    trailing = {
                        StatusTag(
                            if (failed) "Needs review" else "Queued",
                            if (failed) Tone.CLAY else Tone.OCHRE,
                        )
                    },
                    showDivider = false,
                )
                if (failed) {
                    TextButton(onClick = { review = !review }) { Text(if (review) "Hide saved workout" else "Review saved workout") }
                    if (review) {
                        body.started_at?.let { Text("Started: $it") }
                        body.ended_at?.let { Text("Ended: $it") }
                        body.duration_min?.let { Text("Duration: $it minutes") }
                        body.exercises.forEach { exercise ->
                            Text(exercise.name)
                            exercise.sets.forEach { set -> Text(listOfNotNull(
                                set.reps?.let { "$it reps" }, set.weight?.let { "$it kg" },
                                set.distance_m?.let { "$it m" }, set.duration_seconds?.let { "$it seconds" },
                            ).joinToString(" · ")) }
                        }
                        body.notes?.let { Text(it) }
                    }
                    if (!blocked) MutedText("Review your saved workout. Retry sends the same captured entry.")
                    if (editable) Row {
                        // USER_RETRY: a tap must replace the replay already backing off, not be
                        // kept behind it (ReplayTrigger).
                        if (!blocked) TextButton(onClick = { change {
                            val current = queue.snapshot().firstOrNull { it.idempotencyKey == entry.idempotencyKey }
                            if (current != null && current.retryBlockedReason == null && current.confirmedId == null) {
                                queue.setFailure(entry.idempotencyKey, null)
                                if (queue.prepareForSend(entry.idempotencyKey, queue.retryClock.wallMs()) != null)
                                    OfflineReplay.schedule(context, ReplayTrigger.USER_RETRY)
                            }
                        } }) { Text("Retry sync") }
                        TextButton(onClick = { discard = entry }) { Text("Discard") }
                    }
                }
            }
        }
        error?.let { WriteError(it) }
    }
    discard?.let { entry ->
        com.dossiermd.ui.design.ConfirmDialog(
            title = "Discard saved workout?",
            body = "This removes the copy on this device. It may already be in your saved history.",
            confirmLabel = "Discard",
            dismissLabel = "Keep",
            destructive = true,
            onConfirm = { change { queue.remove(entry.idempotencyKey); discard = null } },
            onDismiss = { discard = null },
        )
    }
}
