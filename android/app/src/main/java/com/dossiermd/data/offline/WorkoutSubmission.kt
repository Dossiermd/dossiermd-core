package com.dossiermd.data.offline

import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.ui.OfflineState
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

class WorkoutRejected(val status: Int) : Exception("Workout was not accepted ($status). Your draft is still here.")

/**
 * A body this large is not a tiny quick-log POST: a GPS route of a long run is hundreds of KB, and
 * [OfflinePolicy.WRITE_DEADLINE_MS] abandoned it on a slow but WORKING uplink — saved on the device,
 * and the whole app flipped offline after every long run. Roughly what a poor uplink moves in that
 * deadline.
 */
private const val LARGE_WORKOUT_BODY_CHARS = 32 * 1024

/**
 * Capture a new workout durably, then try to send it.
 *
 * [send] answers with the status of DossierMD's OWN answer, and throws an [IOException] when the
 * answer means DossierMD could not be reached (`replayUnreachable`: a 5xx, an appliance's non-JSON
 * 401/403, or a non-JSON 2xx — status class alone cannot tell a hotel portal's HTML 403, or the 200
 * sign-in page OkHttp followed its redirect to, from DossierMD answering). Only a 4xx from
 * DossierMD itself is a [WorkoutRejected], and only DossierMD's 2xx removes the capture.
 */
internal suspend fun captureWorkout(
    queue: OfflineQueue?, entry: OfflineQueue.PendingWrite, attemptOnline: Boolean,
    // Nullable rather than a suspend-lambda default capturing `queue`/`entry`: that default crashes
    // the Kotlin JVM backend ("has no continuation") during IR lowering.
    isCurrent: () -> Boolean, capture: (suspend () -> Unit)? = null,
    send: suspend (OfflineQueue.PendingWrite) -> Int,
): QuickLogOutcome {
    fun checkOwner() { if (!isCurrent()) throw CancellationException("Workout owner changed") }
    checkOwner()
    // Every queue call opens or re-seals the WHOLE queue file with AES-GCM and fsyncs it, and both
    // callers (the finish dialog, the GPS route save) run on the Compose main dispatcher — online
    // too, where one save pays for three of them. So each one runs on IO.
    val alreadyCaptured = withContext(Dispatchers.IO) {
        val captured = queue?.projectionSnapshot()?.any { it.idempotencyKey == entry.idempotencyKey } == true
        checkOwner()
        // Persist inside the repository owner/publication boundary when supplied.
        if (capture != null) capture() else queue?.enqueue(entry)
        checkOwner()
        captured
    }
    if (alreadyCaptured || (!attemptOnline && queue != null)) return QuickLogOutcome.SAVED_OFFLINE
    queue?.sendMutex?.lock()
    try {
        checkOwner()
        val stored = if (queue == null) entry else withContext(Dispatchers.IO) {
            val rows = queue.snapshot()
            if (rows.takeWhile { it.idempotencyKey != entry.idempotencyKey }.any {
                it.willReplay && it.familyId == entry.familyId && !replayIndependent(it, entry)
            }) return@withContext null
            queue.prepareForSend(entry.idempotencyKey, queue.retryClock.wallMs())
        } ?: return QuickLogOutcome.SAVED_OFFLINE
        checkOwner()
        // Bounded like a quick-log attempt. The send used to run bare, on the unwrapped client, so a
        // network that associates but never routes held the finish dialog — which cannot be dismissed
        // while it saves — through the socket timeouts. Giving up loses nothing: the capture above is
        // durable and replays under the same key, so a request the server did commit is answered with
        // that workout's receipt rather than creating a second one. A body the size of a GPS route
        // gets the budget every other user-blocking write gets ([LARGE_WORKOUT_BODY_CHARS]).
        val deadline = if (stored.bodyJson.length > LARGE_WORKOUT_BODY_CHARS) OfflinePolicy.FORM_WRITE_DEADLINE_MS
        else OfflinePolicy.WRITE_DEADLINE_MS
        val status = try {
            // An InterruptedIOException, as boundedRead raises: a transport failure by TYPE, so with no
            // queue to fall back on it still reads as "could not reach DossierMD" at either deadline.
            withTimeoutOrNull(deadline) { send(stored) }
                ?: throw java.io.InterruptedIOException("write timed out after $deadline ms")
        } catch (e: IOException) {
            checkOwner()
            if (queue == null) throw e
            // Known-offline from here, as quickLog does: the next save goes straight to the queue instead
            // of paying the deadline again. The recovery loop clears it. An app lock is not offline.
            if (e !is AppLockedException) OfflineState.markOffline(null)
            return QuickLogOutcome.SAVED_OFFLINE
        }
        checkOwner()
        if (status in 200..299) {
            withContext(Dispatchers.IO) { queue?.remove(entry.idempotencyKey) }
            return QuickLogOutcome.SYNCED
        }
        // 401 is "this session", never "this body" ([applyReplayResponse]): the capture stays queued for
        // the drain. It used to be deleted and reported as a refused workout. Twin of iOS
        // `Data/Offline/WorkoutSubmission.swift captureWorkout`.
        if (status == 401) {
            if (queue == null) throw WorkoutRejected(status)
            return QuickLogOutcome.SAVED_OFFLINE
        }
        if (status in 400..499) {
            withContext(Dispatchers.IO) { queue?.remove(entry.idempotencyKey) }
            throw WorkoutRejected(status)
        }
        // A 5xx: DossierMD could not take it right now. The capture stays queued, and the app goes
        // known-offline as it does for a dropped connection, so the next save does not pay again.
        if (queue == null) throw IOException("Workout server unavailable")
        OfflineState.markOffline(null)
        return QuickLogOutcome.SAVED_OFFLINE
    } finally { queue?.sendMutex?.unlock() }
}

internal suspend fun applyReplayResponse(queue: OfflineQueue, entry: OfflineQueue.PendingWrite, status: Int): Boolean {
    when {
        status in 200..299 -> queue.remove(entry.idempotencyKey)
        status == 401 -> return false
        // A rejected entry is RETAINED, whatever its kind, and surfaces as "Needs review".
        //
        // This used to delete everything but a workout, and the queue is the only copy — the
        // capture path serialised the body into the encrypted FIFO and told the user "Saved on
        // this device". So an ordinary multi-device 4xx (a 403 after a role change, a 404 because
        // the member or supplement was deleted from the web app, a 422 from a phone whose clock
        // is fast) destroyed a medical entry, and the single trace was a notification that
        // early-returns when POST_NOTIFICATIONS is denied.
        //
        // Nothing else has to change for the retained row to render: `QueuedWrite.statusLabel`
        // already says "Needs review" for any kind, every kind already has a decoder, and `peek`
        // already skips a failed entry so a retained row cannot block the drain.
        //
        // This and `OfflineQueue.recordServerFailure` (the drain parking a body the server keeps
        // failing with a 5xx) are the ONLY places a failure is RECORDED, so they are the only places
        // that can make a row stop replaying. Two readers outside the drain depend on that:
        // `OfflineQueue.peek` (which must not hand a refused row to the replayer) and
        // `ui/JournalScreen.kt journalQueuedDayCondemnsServerCopy` (which treats a row that WILL
        // replay as licence to edit a journal day this device cannot read, because the server's
        // copy of that day is already condemned by it). A new way to stop a row replaying belongs
        // in `PendingWrite.willReplay`, not in a second status field only this branch knows about.
        status in 400..499 -> queue.setFailure(entry.idempotencyKey, status)
        else -> return false
    }
    return true
}
