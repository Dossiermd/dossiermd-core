package com.dossiermd.data.offline

import android.Manifest
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.dossiermd.DossierMDApp
import com.dossiermd.MainActivity
import com.dossiermd.R
import com.dossiermd.data.AppGson
import com.dossiermd.notify.CHANNEL_STATUS
import com.dossiermd.notify.ensureNotificationChannel
import com.dossiermd.notify.pollForSession
import java.io.IOException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Why a replay is being scheduled — which decides the unique-work policy.
 *
 * A one-shot that has already retried is sitting in WorkManager's exponential backoff (30 s,
 * doubling), and `KEEP` keeps THAT instance. That is right after a capture (the drain is coming
 * anyway and restarting it would cancel one in flight), and wrong the moment a usable session
 * appears: the freshly minted access token is exactly what the backing-off instance was missing,
 * and the user would wait out a backoff measured in hours for entries they can see queued.
 */
enum class ReplayTrigger(val policy: ExistingWorkPolicy) {
    /** An entry was just queued, or the app started. Let an in-flight drain finish. */
    CAPTURE(ExistingWorkPolicy.KEEP),

    /** A session just became usable (recovery succeeded, or the app came to the foreground). */
    SESSION_READY(ExistingWorkPolicy.REPLACE),

    /** The user tapped "Retry sync" on a refused entry, or corrected it and saved it again. The same reasoning as [SESSION_READY]
     *  for a different reason: a person is waiting and watching that row, and a backoff measured
     *  in hours is not an answer to a tap. `KEEP` hands the tap to the instance that is already
     *  backing off, so the row reads "Queued" for ever with nothing having happened. */
    USER_RETRY(ExistingWorkPolicy.REPLACE),
}

/** Schedules the offline-queue replay: a network-constrained one-shot, unique per
 *  [ReplayTrigger] policy so an in-flight drain isn't restarted by a capture but IS restarted
 *  once a session lands. Enqueued on app start, on foreground, and after every offline capture
 *  ([com.dossiermd.data.DossierMDRepository]'s quick-log path). */
object OfflineReplay {
    private const val UNIQUE = "mm-offline-replay"

    fun schedule(context: Context, trigger: ReplayTrigger = ReplayTrigger.CAPTURE) {
        WorkManager.getInstance(context).enqueueUniqueWork(
            UNIQUE,
            trigger.policy,
            OneTimeWorkRequestBuilder<ReplayWorker>()
                .setConstraints(
                    // Deliberately CONNECTED, exempt from "Sync only on Wi-Fi": this drains queued
                    // user data still waiting to be saved (tiny POSTs), not a background sync.
                    Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build(),
                )
                .build(),
        )
    }
}

/**
 * Drains the offline write queue FIFO. Each entry is sent
 * verbatim (POST, or PUT for the journal upsert — [sendReplay]) with its `Idempotency-Key`
 * header, so a replay that already landed (drain crashed
 * after the POST, before the dequeue) answers `{"id": …, "idempotent_replay": true}` with the
 * original 2xx and is simply dequeued — never double-logged.
 *
 * Outcome rules: DossierMD's 2xx → dequeue + continue; 401 → stop and retry later (an auth
 * hiccup isn't bad data — dropping a valid entry over an expired token would lose it); a 428
 * asking for vault keys ([replayAwaitsVaultKeys]) or the restore 503 → stop, every entry left live,
 * nothing counted against it; 409/other
 * 4xx from DossierMD → RETAIN the entry, whatever its kind, with a visible failed-sync state, and
 * notify unless it is a workout (which is reviewable on the Exercise screen with no notification
 * permission). Refused entries are skipped until an explicit retry; their encrypted body stays
 * reviewable. Anything that means "could not reach DossierMD" ([replayUnreachable]: a transport
 * error, a 5xx, an appliance's non-JSON 4xx, a non-JSON 2xx such as the page a portal
 * redirected the POST to) → stop, entry left live, WorkManager retries with backoff. One
 * exception: a failure that may be about the entry itself ([replayMayBlameEntry]) first passes over
 * it to the next that may go first ([replayIndependent]). If DossierMD answers that one, the failure
 * counts against the entry. When no other entry gets an answer, one `/me` read decides instead
 * ([dossierMDAnswers]). After [SERVER_FAILURES_BEFORE_REVIEW] such drains the entry is parked for
 * review like a refusal. After a successful drain the vault is refreshed so the snapshot reflects
 * the replayed rows.
 */
class ReplayWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    // TWIN: iOS Data/Offline/ReplayWorker.swift. An unadopted replay still drains/retains rows;
    // only its OS notice is skipped. Notify is synchronous and joins the publication monitor.
    override suspend fun doWork(): Result {
        val repo = (applicationContext as? DossierMDApp ?: return Result.success()).repository
        val publication = repo.tokens.reminderPublication
        val noticeLease = publication.capture()
        val queue = repo.offlineQueue()
        val queueOwner = repo.offlineScope()
        val doses = queuedDoses(queue)
        val outcome = try {
            drainOfflineQueue(repo) { count ->
                if (noticeLease != null) publication.withLease(noticeLease) {
                    if (queue != null && repo.offlineQueue() === queue && repo.offlineScope() == queueOwner &&
                        queueOwner == (noticeLease.scope.userId to noticeLease.scope.familyId)) {
                        notifySyncFailed(applicationContext, count)
                    }
                }
            }
        } finally {
            // The dose alarms were saved before these doses reached the server. Also when this run is
            // replaced: its successor finds them sent.
            withContext(NonCancellable) {
                if ((doses - queuedDoses(queue)).isNotEmpty()) pollForSession(applicationContext, repo)
            }
        }
        return when (outcome) {
            ReplayOutcome.DONE -> Result.success()
            ReplayOutcome.RETRY_LATER -> Result.retry()
        }
    }
}

private suspend fun queuedDoses(queue: OfflineQueue?): Set<String> = runCatching {
    queue?.snapshot()?.filter { it.willReplay && it.kind == "supplement_intake" }?.map { it.idempotencyKey }?.toSet()
}.getOrNull().orEmpty()

/** What one drain attempt asks of WorkManager — decided WITHOUT it, so the rules above are
 *  unit-testable (the `applyReplayResponse` precedent in ReplayDispatch.kt). */
internal enum class ReplayOutcome { DONE, RETRY_LATER }

/** The drain itself. [onRefused] reports how many entries the server REFUSED (4xx) during this
 *  drain — a refused entry is retained on the device as "Needs review", never dropped, so the
 *  report is a "these need you", not a "these are gone". */
internal suspend fun drainOfflineQueue(
    repo: com.dossiermd.data.DossierMDRepository,
    onRefused: (Int) -> Unit,
): ReplayOutcome {
    val queue = repo.offlineQueue() ?: return ReplayOutcome.DONE
    val owner = repo.offlineScope() ?: return ReplayOutcome.DONE
    queue.sendMutex.lock()
    return try {
        drainOwnedQueue(repo, queue, owner, onRefused)
    } catch (_: QueueCannotOpenException) {
        // Nothing can be sent from a queue that cannot be opened, and a backoff will not change
        // that. Its file is kept; the next session-ready drain looks again.
        ReplayOutcome.DONE
    } finally {
        queue.sendMutex.unlock()
    }
}

private suspend fun drainOwnedQueue(
    repo: com.dossiermd.data.DossierMDRepository,
    queue: OfflineQueue,
    owner: Pair<String, String>,
    onRefused: (Int) -> Unit,
): ReplayOutcome {
    suspend fun current() = repo.hasSession() && repo.offlineScope() == owner && repo.offlineQueue() === queue
    // A scope transition while waiting cannot lend this queue's lease to its replacement.
    if (!repo.prepareQueuedSend()) return if (repo.queuedAuthRetryable()) ReplayOutcome.RETRY_LATER else ReplayOutcome.DONE
    if (!current() || queue.size() == 0) return ReplayOutcome.DONE
    // Locked (memory wiped), logged out, or holding only a sealed refresh token after an
    // offline unlock → no usable token; wait for the next unlock or recovery, which schedules
    // this again with ReplayTrigger.SESSION_READY. Deliberately NOT a retry: WorkManager grows
    // the backoff on every one (30 s, doubling), so a phone that spent a locked night
    // connected came back with its queued entries an hour away from sending.
    if (!repo.hasSession()) return ReplayOutcome.DONE

    var drained = false
    var refused = 0
    // Entries this drain sent and got a failure for: not sent again in this drain, and nothing that
    // must follow one of them ([replayIndependent]) is sent ahead of it.
    val passedOver = mutableSetOf<String>()
    // The latest of them, until another entry's answer shows DossierMD is up after all. A page's 4xx is
    // held as a 502: kept as a 403 or 404, it would read as DossierMD's own refusal, and the screens
    // offer no Retry for those.
    var unconfirmed: Pair<OfflineQueue.PendingWrite, Int>? = null
    var asked = false

    /** Count the failure in [unconfirmed] against its entry. True when that parked it. */
    suspend fun strike(): Boolean {
        val (failed, code) = unconfirmed ?: return false
        unconfirmed = null
        val parked = queue.recordServerFailure(failed.idempotencyKey, code, SERVER_FAILURES_BEFORE_REVIEW)
        if (parked && failed.kind != "workout") refused++
        return parked
    }

    /** No other entry's answer can show whether DossierMD is up, so ask it, once per drain: a drain
     *  blames one entry at most this way, and an outage blames none. A 503 says "not now", which a read
     *  that works does not contradict. True when that parked it. */
    suspend fun strikeIfDossierMDAnswers(): Boolean {
        if ((unconfirmed?.second ?: 503) == 503 || asked) return false
        asked = true
        if (!dossierMDAnswers(repo, owner.first) || !repo.prepareQueuedSend() || !current()) return false
        return try { strike() } catch (_: IOException) { false }
    }

    // The loop is a local function so that EVERY way it can end — drained dry, owner changed,
    // transport failure, 401, 5xx, an unwritable queue — passes through the ONE report below.
    // It used to hang the report on individual `return`s and carried it on exactly one of them,
    // the transport failure. After a 4xx refusal, a 401, a 5xx, an unwritable queue or an owner
    // change all returned without a word — and the next drain began counting at 0, because `peek`
    // skips the entry it had just parked. So on a queue where a refusal is followed by anything
    // but a clean finish, the user was never told, on any run.
    suspend fun sendQueued(): ReplayOutcome {
        while (true) {
            if (!repo.prepareQueuedSend()) return if (repo.queuedAuthRetryable()) ReplayOutcome.RETRY_LATER else ReplayOutcome.DONE
            if (!current()) return ReplayOutcome.DONE
            val candidate = nextReplay(queue, owner.second, passedOver)
            if (candidate == null) {
                if (queue.snapshot().none { it.willReplay && it.idempotencyKey in passedOver }) return ReplayOutcome.DONE
                // Parked now: what had to wait behind it may go.
                if (strikeIfDossierMDAnswers()) continue
                return ReplayOutcome.RETRY_LATER
            }
            val entry = try {
                queue.prepareForSend(candidate.idempotencyKey, queue.retryClock.wallMs())
            } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
            } catch (_: Exception) { return ReplayOutcome.RETRY_LATER } ?: continue
            if (!current()) return ReplayOutcome.DONE
            val response = try {
                sendReplayPuttingTimeRight(repo.rawApi, queue, entry) { current() } // POST, or PUT for the journal upsert
            } catch (e: IOException) {
                // Still offline / flaky transport: stop, retry later with backoff.
                return ReplayOutcome.RETRY_LATER
            }
            val status = response.code()
            val unreachable = replayUnreachable(response)
            val confirmedId = if (!unreachable && response.isSuccessful) runCatching {
                // TWIN: iOS ApiService.replayQuickLogReceipt; the optional replay flag is strict too.
                AppGson.fromJson(response.body()?.string(), com.dossiermd.data.CreateReceipt::class.java)?.verifiedId()
            }.getOrNull() else null
            val failureBody = if (!unreachable && status in 400..499) response.errorBody()?.string() else null
            // Records being restored / a busy gate is an exact JSON 503 for EVERY entry.
            val restoreRefused = status == 503 &&
                com.dossiermd.data.isRestoreRefusalBody(status, response.errorBody()?.string())
            // tno_v3: a 428 asking for vault keys this device does not hold right now.
            val awaitsVaultKeys = replayAwaitsVaultKeys(status, failureBody)
            response.body()?.close(); response.errorBody()?.close()
            if (!repo.prepareQueuedSend()) return if (repo.queuedAuthRetryable()) ReplayOutcome.RETRY_LATER else ReplayOutcome.DONE
            if (!current()) return ReplayOutcome.DONE
            // Records being restored (or a busy gate) answer every entry the same: stop now, keep
            // them all live and record nothing against this one (no pass-over, no server-failure
            // count toward review). WorkManager's backoff tries again.
            if (restoreRefused) return ReplayOutcome.RETRY_LATER
            // The same for a 428 asking for vault keys ([replayAwaitsVaultKeys]): not a verdict on
            // this entry, so it is not parked as "Needs review" and nothing is counted against it.
            // The drain stops until a usable session with keys (SESSION_READY) runs it again.
            if (awaitsVaultKeys) {
                // Remembered, so the unlock that brings the keys runs the drain again at once
                // (`repo.onVaultUnlocked`) rather than after WorkManager's backoff.
                repo.noteReplayAwaitsVaultKeys()
                return ReplayOutcome.RETRY_LATER
            }
            // A 5xx, an appliance's HTML 4xx, or the 200 page a portal redirected the POST to, is
            // not a verdict on this entry: leave it live and let WorkManager's backoff try again,
            // exactly as for a dropped connection.
            //
            // Except that a body the server fails DETERMINISTICALLY used to sit at the head for ever —
            // every drain sent it, got the 500 and stopped, and everything captured after it waited
            // behind it at a backoff that grows to five hours. So does one a proxy refuses every time
            // with a page of its own. So ONE failure passes over its entry to the next that may go
            // first; a second in a row looks like an outage, and the drain stops.
            if (unreachable) {
                if (!replayMayBlameEntry(status)) return ReplayOutcome.RETRY_LATER
                if (unconfirmed != null) {
                    strikeIfDossierMDAnswers()
                    return ReplayOutcome.RETRY_LATER
                }
                passedOver += entry.idempotencyKey
                unconfirmed = entry to if (status < 500) 502 else status
                continue
            }
            // `applyReplayResponse` decides every outcome already: 2xx dequeues, 4xx parks the
            // entry as "Needs review", and BOTH a 401 (this session, never this body) and a 5xx
            // leave it queued and answer false. So false IS the retry-later signal here, which is
            // why the per-status branches that used to follow this call could never be reached.
            try {
                if (status in 200..299) {
                    val id = confirmedId ?: return ReplayOutcome.RETRY_LATER
                    queue.acknowledge(entry.idempotencyKey, id)
                } else if (status in 400..499 && status != 401) {
                    queue.setFailure(entry.idempotencyKey, status, failureBody)
                } else if (!applyReplayResponse(queue, entry, status)) return ReplayOutcome.RETRY_LATER
            } catch (_: IOException) { return ReplayOutcome.RETRY_LATER }
            // DossierMD just answered this entry, so the failure before it was about THAT entry, not the
            // server. A few of those and it is parked for review like a refusal, so it stops being
            // sent — and stops holding the entries that must follow it.
            try { strike() } catch (_: IOException) { return ReplayOutcome.RETRY_LATER }
            if (status in 200..299) {
                drained = true
            } else {
                // Only a 4xx gets past `applyReplayResponse` without a `false`. A refused WORKOUT
                // deliberately does not count toward the report: it stays reviewable on the
                // Exercise screen whether or not POST_NOTIFICATIONS was ever granted.
                if (entry.kind != "workout") refused++
            }
        }
    }

    val outcome = sendQueued()
    // Only report while this drain's queue is still the live one. A sign-out racing the drain —
    // including one this drain caused, when a 401's refresh is itself rejected — runs
    // `wipeOfflineVault()`, and a notification saying the entries are "still saved on this device"
    // would then be pointing at files that have just been deleted.
    if (refused > 0 && current()) onRefused(refused)
    if (outcome == ReplayOutcome.DONE && drained && current()) {
        // The replayed rows are server-side now — refresh the snapshot to include them.
        runCatching {
            val session = repo.loadSession(refreshVault = false, applyPreferences = false, background = true)
            if (current() && session.me.id == owner.first && session.activeFamilyId == owner.second) {
                repo.refreshVaultNow(session, queueOwner = queue)
            }
        }
    }
    return outcome
}

/** Whether DossierMD itself answers right now, with this person's own account. A failed or
 *  unreadable read is no. TWIN: iOS ReplayWorker `dossierMDAnswers`. */
private suspend fun dossierMDAnswers(repo: com.dossiermd.data.DossierMDRepository, userId: String): Boolean = try {
    withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) { repo.rawApi.me().id == userId } == true
} catch (cancelled: kotlinx.coroutines.CancellationException) {
    throw cancelled
} catch (_: Exception) {
    false
}

/**
 * How many drains may see an entry fail while DossierMD answers other requests before it is
 * parked for review. More than one, so a server that failed one request mid-restart does not ask the
 * user about an entry that would have gone through; few enough that a poisoned entry is surfaced
 * within minutes of WorkManager's backoff rather than retried, unseen, for ever.
 */
private const val SERVER_FAILURES_BEFORE_REVIEW = 3

/**
 * The next entry the drain should send: the first live one for [familyId] that this drain has not
 * already sent, and that nothing it passed over ([passedOver], still live) must precede.
 */
private suspend fun nextReplay(queue: OfflineQueue, familyId: String, passedOver: Set<String>): OfflineQueue.PendingWrite? {
    if (passedOver.isEmpty()) return queue.peek(familyId)
    val live = queue.snapshot().filter { it.willReplay && it.familyId == familyId }
    val held = live.filter { it.idempotencyKey in passedOver }
    return live.firstOrNull { next -> next.idempotencyKey !in passedOver && held.all { replayIndependent(it, next) } }
}

private const val SYNC_FAILED_NOTIF_ID = 48_0043

/**
 * The refusal notification's words, extracted so they can be asserted (the copy-in-a-function
 * precedent the rest of this codebase uses).
 *
 * It must NOT say the entry was discarded or ask for it to be re-entered. `applyReplayResponse`
 * retains a refused entry and the app renders it as "Needs review" with Retry / Discard, so a
 * user who re-entered it and then tapped "Retry sync" on the row still sitting there would end
 * up with two entries for the same day — from a notification that told them to.
 *
 * Same voice as [com.dossiermd.ui.REFUSED_ENTRY_RECEIPT], which is what the row itself says.
 */
// TWIN: iOS ReplayWorker.swift, word for word.
internal fun refusedSyncNotificationTitle(count: Int): String =
    if (count == 1) "The server wouldn't accept an entry" else "The server wouldn't accept $count entries"

internal fun refusedSyncNotificationBody(count: Int): String = if (count == 1) {
    "It's still saved on this device. Open DossierMD to retry it or discard it."
} else {
    "They're still saved on this device. Open DossierMD to retry them or discard them."
}

/** ONE collapsed notification for entries the server rejected during replay (fixed id, so
 *  repeated failures update rather than stack). */
private fun notifySyncFailed(context: Context, count: Int) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
        PackageManager.PERMISSION_GRANTED
    ) {
        return
    }
    ensureNotificationChannel(context)
    val intent = Intent(context, MainActivity::class.java)
        .addFlags(
            Intent.FLAG_ACTIVITY_NEW_TASK or
                Intent.FLAG_ACTIVITY_CLEAR_TOP or
                Intent.FLAG_ACTIVITY_SINGLE_TOP,
        )
    val pending = PendingIntent.getActivity(
        context,
        SYNC_FAILED_NOTIF_ID,
        intent,
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )
    val body = refusedSyncNotificationBody(count)
    val notification = NotificationCompat.Builder(context, CHANNEL_STATUS)
        .setCategory(NotificationCompat.CATEGORY_ERROR)
        .setSmallIcon(R.drawable.ic_stat_notify)
        .setContentTitle(refusedSyncNotificationTitle(count))
        .setContentText(body)
        .setStyle(NotificationCompat.BigTextStyle().bigText(body))
        .setAutoCancel(true)
        .setContentIntent(pending)
        .setPriority(NotificationCompat.PRIORITY_DEFAULT)
        .build()
    NotificationManagerCompat.from(context).notify(SYNC_FAILED_NOTIF_ID, notification)
}
