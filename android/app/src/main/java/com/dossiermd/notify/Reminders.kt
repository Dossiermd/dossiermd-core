package com.dossiermd.notify

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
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
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.ListenableWorker
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.dossiermd.DevLog
import com.dossiermd.MainActivity
import com.dossiermd.DossierMDApp
import com.dossiermd.R
import com.dossiermd.data.BackgroundJob
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.BackgroundSettings
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.TokenStore
import com.dossiermd.data.intervalMinutesFor
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.notificationDestinationFor
import java.util.concurrent.TimeUnit
import java.time.Clock
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.job
import kotlinx.coroutines.withContext
import com.dossiermd.ui.fmtTime
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.withTimeoutOrNull

const val CHANNEL_REMINDERS = "reminders"

/** Calendar reminders, readings-due, and family-health alerts → device notifications.
 *  Polls the server's notification feed in the background (no FCM needed); the feed
 *  already includes event reminders and "take this reading" reminders. */
fun ensureNotificationChannel(context: Context) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
        val channel = NotificationChannel(
            CHANNEL_REMINDERS,
            "Reminders & alerts",
            NotificationManager.IMPORTANCE_DEFAULT,
        ).apply { description = "Calendar reminders, readings due, and family-health alerts." }
        context.getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
    }
}

object Reminders {
    /** Prior-process notices keep their old disclosure. Remove them when app lock is armed,
     *  without rebuilding cached actions or touching foreground-service notifications.
     *  TWIN: iOS Reminders.neutralizeExistingReminders (passive, inert stale replacements). */
    fun clearShadeForAppLock(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.activeNotifications.filter { it.notification.channelId == CHANNEL_REMINDERS }.forEach {
            manager.cancel(it.tag, it.id)
        }
    }

    private const val PERIODIC = "mm-reminders"
    /** The one-off poll's unique-work name, and the tag EVERY one-off poll carries (this one and
     *  the next-due wake) — see [ReminderWorker]: a one-off run has no period to fall back on. */
    internal const val ONESHOT = "mm-reminders-now"
    private const val NEXT_DUE = "reminder-next-due"
    private const val HEALTH_PERIODIC = "mm-health-sync"
    private const val CGM_PERIODIC = "mm-cgm-sync"
    private const val SCREENTIME_PERIODIC = "mm-screentime-sync"
    private fun net() = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    /** Constraints for the two syncs the "Sync only on Wi-Fi" setting governs — the health and
     *  screen-time pulls. Everything else deliberately stays on [net] (see each scheduler). */
    private fun bgNet(wifiOnly: Boolean) = Constraints.Builder()
        .setRequiredNetworkType(if (wifiOnly) NetworkType.UNMETERED else NetworkType.CONNECTED)
        .build()

    /** Background check a few times a day (a reminder with a clock time also gets its own
     *  one-shot wake — see ReminderWake.kt), plus an
     *  automatic Health Connect sync so vitals flow in without tapping "Sync now". Cadence and
     *  network come from this device's Data & background settings; one blocking DataStore read,
     *  the same startup pattern as (and immediately after) `DossierMDApp.onCreate`'s environment
     *  read, so the file is already warm. */
    fun schedule(context: Context) {
        val settings = TokenStore(context).backgroundSettingsBlocking()
        scheduleReminderPoll(context, settings)
        scheduleHealthSync(context, settings)
    }

    fun scheduleReminderPoll(context: Context, settings: BackgroundSettings) {
        // UPDATE (WorkManager 2.8+) rewrites the existing WorkSpec in place and KEEPS the original
        // period start, which is what makes re-scheduling on every app start — and right after a
        // settings change — free: no burst of runs, an unchanged spec is a harmless self-update,
        // and a run already in flight finishes under the old spec. KEEP (what these used before)
        // silently ignores interval and constraint changes for the life of the enqueued work, so a
        // settings change would never reach it. Never revert any of these to KEEP.
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(
            PERIODIC,
            ExistingPeriodicWorkPolicy.UPDATE,
            PeriodicWorkRequestBuilder<ReminderWorker>(
                intervalMinutesFor(BackgroundJob.REMINDER_POLL, settings.level),
                TimeUnit.MINUTES,
            ).setConstraints(net()).build(),
        )
    }

    /** Cancel only reminder jobs. Operations are awaited by ReminderPublication before adoption. */
    fun cancelPolls(context: Context): List<androidx.work.Operation> {
        // A headless TokenStore can retire before WorkManager has ever been initialized.
        val manager = try { WorkManager.getInstance(context) } catch (_: IllegalStateException) { return emptyList() }
        return listOf(PERIODIC, ONESHOT, NEXT_DUE).map { manager.cancelUniqueWork(it) }
    }

    /** Periodic on-device Health Connect sync. Scheduled on login/app-start and re-applied when
     *  the settings change; cancelled on logout — and cancelled here when the user turns the
     *  health job off. The worker itself no-ops when there's no session or Health Connect access. */
    fun scheduleHealthSync(context: Context) =
        scheduleHealthSync(context, TokenStore(context).backgroundSettingsBlocking())

    private fun scheduleHealthSync(context: Context, settings: BackgroundSettings) {
        if (!settings.jobHealth) {
            cancelHealthSync(context)
            return
        }
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(
            HEALTH_PERIODIC,
            ExistingPeriodicWorkPolicy.UPDATE,
            PeriodicWorkRequestBuilder<HealthSyncWorker>(
                intervalMinutesFor(BackgroundJob.HEALTH_SYNC, settings.level),
                TimeUnit.MINUTES,
            ).setConstraints(bgNet(settings.wifiOnly)).build(),
        )
    }

    /** Stop the periodic Health Connect sync (called on logout). */
    fun cancelHealthSync(context: Context) {
        WorkManager.getInstance(context).cancelUniqueWork(HEALTH_PERIODIC)
    }

    /** Periodic on-device LibreView (CGM) pull. 15 min (the balanced cadence) = WorkManager's
     *  minimum periodic interval and matches the server-side connector's cadence. Enqueued only
     *  when a CGM is connected on this device (the worker also self-guards); cancelled on
     *  disconnect/logout.
     *
     *  Deliberately exempt from "Sync only on Wi-Fi" — it keeps [net]'s plain CONNECTED. The
     *  broadcast buffer holds only the newest 60 readings of a ~1/min feed and broadcast-only
     *  users have no backfill to catch up from, so gating a glucose flush on Wi-Fi would silently
     *  lose medical data; the payloads are a few KB. */
    fun scheduleCgmSync(context: Context) {
        val settings = TokenStore(context).backgroundSettingsBlocking()
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(
            CGM_PERIODIC,
            ExistingPeriodicWorkPolicy.UPDATE,
            PeriodicWorkRequestBuilder<CgmSyncWorker>(
                intervalMinutesFor(BackgroundJob.CGM_SYNC, settings.level),
                TimeUnit.MINUTES,
            ).setConstraints(net()).build(),
        )
    }

    /** Stop the periodic CGM pull (on disconnect / logout). */
    fun cancelCgmSync(context: Context) {
        WorkManager.getInstance(context).cancelUniqueWork(CGM_PERIODIC)
    }

    /** Periodic on-device screen-time sync (Android UsageStats). Screen time is a daily metric,
     *  so a relaxed cadence is plenty. Enqueued only when the user turned it on; the worker
     *  self-guards too. Cancelled on turn-off / logout. */
    fun scheduleScreenTimeSync(context: Context) {
        val settings = TokenStore(context).backgroundSettingsBlocking()
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(
            SCREENTIME_PERIODIC,
            ExistingPeriodicWorkPolicy.UPDATE,
            PeriodicWorkRequestBuilder<ScreenTimeSyncWorker>(
                intervalMinutesFor(BackgroundJob.SCREEN_TIME_SYNC, settings.level),
                TimeUnit.MINUTES,
            ).setConstraints(bgNet(settings.wifiOnly)).build(),
        )
    }

    fun cancelScreenTimeSync(context: Context) {
        WorkManager.getInstance(context).cancelUniqueWork(SCREENTIME_PERIODIC)
    }

    /** One-off poll, e.g. right after login / on app open. */
    fun pollNow(context: Context) {
        val work = OneTimeWorkRequestBuilder<ReminderWorker>().setConstraints(net()).addTag(ONESHOT).build()
        WorkManager.getInstance(context).enqueueUniqueWork(ONESHOT, ExistingWorkPolicy.REPLACE, work)
    }

    /** One poll [delayMs] from now — the wake for the next timed reminder ([armReminderWake]).
     *  REPLACE keeps exactly one armed; a worker re-arming from inside this very run only
     *  supersedes itself after its notifications are posted. Same [net] constraint as the
     *  periodic poll and deliberately NOT gated on "Sync only on Wi-Fi" (allowBackgroundRun):
     *  the reminder poll is exempt from it by ruling (a product decision on the Data &
     *  background settings), and a medication reminder held until Wi-Fi returns is the lateness this wake
     *  exists to remove. */
    fun pollAfter(context: Context, delayMs: Long) {
        val work = OneTimeWorkRequestBuilder<ReminderWorker>()
            .setInitialDelay(delayMs, TimeUnit.MILLISECONDS)
            .setConstraints(net())
            // A one-off run like pollNow's: a failure retries on WorkManager's backoff (failedRun)
            // rather than ending as a success that leaves the timed reminder to the next period.
            .addTag(ONESHOT)
            .build()
        WorkManager.getInstance(context).enqueueUniqueWork(NEXT_DUE, ExistingWorkPolicy.REPLACE, work)
    }
}

/** How many times a failed periodic run is retried on WorkManager's backoff — 30 s, then 60 s —
 *  before it waits for its period instead. See [failedRun]. */
internal const val QUICK_RETRIES = 2

/**
 * What a worker returns when a network step failed with [e].
 *
 * `Result.retry()` on its own is the wrong answer for a periodic worker. It puts the spec into
 * WorkManager's backoff, and a backed-off periodic spec is scheduled by that backoff INSTEAD of its
 * period (`WorkSpec.calculateNextRunTime` tests `isBackedOff` before `isPeriodic`), doubling from
 * 30 s to a fixed 5-hour cap. The attempt count is persisted, and the `UPDATE` policy every
 * scheduler above re-enqueues with copies it across, so reopening the app did not clear it: a few
 * hours of server outage left the 15-minute CGM pull up to five hours away after the server came
 * back. `setBackoffCriteria` cannot fix that: it only picks the base delay, the cap is fixed, and
 * every policy still grows with the persisted count.
 *
 * So a periodic run is retried [QUICK_RETRIES] times, and then ends as a success — which resets the
 * attempt count and puts the next run one period out (the `ReplayWorker` precedent: for a periodic
 * worker the period IS the retry). The quick retries are for a blip. Ending at once instead held a
 * 3-hourly reminder poll that met a two-second Wi-Fi handoff back three hours, and that day's
 * reminders with it, where WorkManager's first retry comes 30 s later.
 *
 * The rule covers ANY failure, not only one `OfflinePolicy.isUnreachable` recognises: a connection
 * a restarting server drops mid-exchange arrives as "unexpected end of stream" over an
 * `EOFException`, which is not a transport type there, and a 4xx or a local failure gains nothing
 * from a 5-hour wait either. Two cases keep WorkManager's retry unchanged: DossierMD's own JSON
 * 401/403 (auth handling is out of this rule's scope), and a one-off run ([periodic] false), which
 * has no period to fall back on and is replaced — attempt count and all — the next time it is
 * enqueued. Callers return this BEFORE any widget write: `refreshWidget` renders every failed read
 * as an empty list, so a failed run that reached it would replace the last good snapshot with
 * nothing.
 */
internal fun failedRun(e: Throwable, runAttemptCount: Int, periodic: Boolean = true): ListenableWorker.Result {
    // A stopped worker (constraints lost, cancelled, over its window) is rescheduled by WorkManager
    // itself; a cancellation is not a verdict on the run.
    if (e is CancellationException) throw e
    return if (!periodic || OfflinePolicy.isApiRejection(e) || runAttemptCount < QUICK_RETRIES) {
        ListenableWorker.Result.retry()
    } else {
        ListenableWorker.Result.success()
    }
}

/** Automatic background Health Connect sync (no UI). Skips quietly if not logged in
 *  or Health Connect access isn't granted — and, if access was granted before and is now
 *  gone, notifies the user once so the silent stop doesn't go unnoticed. */
class HealthSyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val app = applicationContext as? DossierMDApp ?: return Result.success()
        val repo = app.repository
        // Biometric lock armed (memory wiped / cold-killed) → no usable token, so we can't
        // authenticate. No-op until the next biometric unlock repopulates the session.
        if (!repo.hasSession()) return Result.success()
        // A permission lookup failure is not evidence that access was revoked.
        val hasPerms = runCatching { repo.health.hasReadablePermissions() }.getOrElse { return Result.success() }
        if (!hasPerms) {
            // Access was granted before and is gone now (revoked in settings, or reset by an
            // OS/health-app update). Tell the user ONCE, then disarm so we don't re-notify every
            // run; the flag re-arms the next time access is confirmed below.
            if (repo.tokens.healthGranted()) {
                postHealthAccessLost(applicationContext)
                repo.tokens.setHealthGranted(false)
            }
            return Result.success()
        }
        // Arm loss-detection while we hold access.
        repo.tokens.setHealthGranted(true)
        // Devices without background-read support still sync on the next foreground resume.
        if (!runCatching { repo.health.canReadInBackground() }.getOrDefault(false)) return Result.success()
        val session = runCatching { repo.loadSession(callDeadlineMs = OfflinePolicy.READ_DEADLINE_MS) }.getOrElse { return failedRun(it, runAttemptCount) }
        if (session.selfMemberId == null) return Result.success()
        runCatching { repo.syncHealth(session) }.getOrElse { return failedRun(it, runAttemptCount) }
        // Same reasoning as the CGM worker: a wearable's readings should reach the widgets and the
        // wrist when they land, not at the next 3-hourly reminder tick.
        runCatching { com.dossiermd.widget.refreshMeasurements(applicationContext, repo, session) }
        return Result.success()
    }
}

/** Automatic on-device LibreView (CGM) pull. No-ops unless a CGM is connected on this device and
 *  we're logged in. The whole pull runs on-device — no LibreView credentials ever reach our
 *  server (they're sealed in the Keystore; see [com.dossiermd.data.CgmCredentialStore]). */
class CgmSyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val app = applicationContext as? DossierMDApp ?: return Result.success()
        val repo = app.repository
        // Biometric lock armed (no token in memory) or logged out → no-op until next unlock.
        if (!repo.hasSession()) return Result.success()
        if (!repo.tokens.cgmConnected()) return Result.success()
        // Stand down while the opt-in live service is actually pulling, so we don't double-poll
        // Abbott. Keyed on a HEARTBEAT rather than the enabled flag: after process death the flag
        // still reads true but nothing is running, and this worker is then the only poller left.
        val live = com.dossiermd.data.liveSyncActive(
            heartbeatMillis = repo.tokens.cgmLiveHeartbeat(),
            intervalMin = repo.tokens.cgmLiveIntervalMin(),
            nowMillis = System.currentTimeMillis(),
        )
        if (live) return Result.success()
        val session = runCatching { repo.loadSession(callDeadlineMs = OfflinePolicy.READ_DEADLINE_MS) }.getOrElse { return failedRun(it, runAttemptCount) }
        // syncCgm records provider/credential problems onto the stored status itself; a throw
        // here is infrastructure (e.g. our own API unreachable) → failedRun.
        val result = runCatching { repo.syncCgm(session) }.getOrElse { return failedRun(it, runAttemptCount) }
        // Push the new glucose straight to the widgets and the watch. Without this the freshest
        // reading on the phone waited for the 3-HOURLY ReminderWorker before it reached a
        // glanceable surface, which made the CGM complication useless. Only when something
        // actually arrived — an empty sync should not cost two more network calls.
        if (result.created > 0) {
            runCatching {
                com.dossiermd.widget.refreshMeasurements(applicationContext, repo, session)
            }.onFailure {
                DevLog.w(com.dossiermd.widget.WEAR_LOG_TAG, it) { "cgm: fast refresh threw" }
            }
        }
        return Result.success()
    }
}

/** Automatic background screen-time sync (no UI). No-ops if logged out or the user turned it
 *  off; usage-access loss is recorded onto the repo's stored status (surfaced on the card). */
class ScreenTimeSyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val app = applicationContext as? DossierMDApp ?: return Result.success()
        val repo = app.repository
        if (!repo.hasSession()) return Result.success()
        if (!repo.tokens.screenTimeEnabled()) return Result.success()
        val session = runCatching { repo.loadSession(callDeadlineMs = OfflinePolicy.READ_DEADLINE_MS) }.getOrElse { return failedRun(it, runAttemptCount) }
        runCatching { repo.syncScreenTime(session) }.getOrElse { return failedRun(it, runAttemptCount) }
        return Result.success()
    }
}

private const val HEALTH_LOST_NOTIF_ID = 48_0042

/** Surfaced once when we detect Health Connect access was granted and later lost, so vitals
 *  silently stopping doesn't go unnoticed. Deep-links to the Health screen to re-grant. */
fun postHealthAccessLost(context: Context) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
        PackageManager.PERMISSION_GRANTED
    ) {
        return
    }
    val intent = Intent(context, MainActivity::class.java)
        .addFlags(
            Intent.FLAG_ACTIVITY_NEW_TASK or
                Intent.FLAG_ACTIVITY_CLEAR_TOP or
                Intent.FLAG_ACTIVITY_SINGLE_TOP,
        )
        .putExtra(MainActivity.EXTRA_NAV_ROUTE, "health")
    val pending = PendingIntent.getActivity(
        context,
        HEALTH_LOST_NOTIF_ID,
        intent,
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )
    val body = "DossierMD lost access to Health Connect, so your vitals aren't syncing. " +
        "Tap to reconnect."
    val notification = NotificationCompat.Builder(context, CHANNEL_REMINDERS)
        .setSmallIcon(R.drawable.ic_stat_notify)
        .setContentTitle("Health sync stopped")
        .setContentText(body)
        .setStyle(NotificationCompat.BigTextStyle().bigText(body))
        .setAutoCancel(true)
        .setContentIntent(pending)
        .setPriority(NotificationCompat.PRIORITY_DEFAULT)
        .build()
    NotificationManagerCompat.from(context).notify(HEALTH_LOST_NOTIF_ID, notification)
}

/** TWIN: iOS Reminders.pollOnce / ReminderPublication. Never borrow an owner after a read. */
class ReminderWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    private var wakeClock: Clock = Clock.systemUTC()
    internal constructor(ctx: Context, params: WorkerParameters, clock: Clock) : this(ctx, params) {
        wakeClock = clock
    }
    override suspend fun doWork(): Result {
        val tag = com.dossiermd.widget.WEAR_LOG_TAG
        // `pollNow`'s one-off run shares this worker but has no period to wait for (see failedRun).
        val periodic = Reminders.ONESHOT !in tags
        val app = applicationContext as? DossierMDApp ?: return Result.success()
        val repo = app.repository
        val publication = repo.tokens.reminderPublication
        val entry = synchronized(repo.tokens.sessionMutationLock) {
            repo.tokens.reminderIdentity()?.let { Triple(it, publication.generation(), publication.capture()) }
        }
        // See HealthSyncWorker: a no-op while the biometric lock is armed (no token in memory).
        if (entry == null) {
            DevLog.i(tag) { "worker: no session (locked or logged out) — nothing to push" }
            // The OTHER half, and the more common one: after process death nothing ran
            // `lockNow`, so no re-render was ever requested and the widgets keep the pre-lock
            // render forever. Re-rendering from the cached snapshot here bounds that window to
            // one poll — `widgetMode` resolves LOCKED because there is no session, which is the
            // very condition that got us into this branch.
            runCatching { com.dossiermd.widget.updateAllWidgets(applicationContext) }
            return Result.success()
        }
        val (identity, generation, capturedLease) = entry
        val job = currentCoroutineContext().job
        publication.currentRetirement?.finish()
        currentCoroutineContext().ensureActive()
        if (!publication.registerPoll(job, identity, generation)) return Result.success()
        try {
            if (!publication.isCurrentBootstrap(identity, generation)) return Result.success()
            val session = runCatching {
                repo.loadSession(callDeadlineMs = OfflinePolicy.READ_DEADLINE_MS,
                    preferredFamilyId = capturedLease?.scope?.familyId)
            }.getOrElse {
                if (it is CancellationException) throw it
                if (!publication.isCurrentBootstrap(identity, generation)) return Result.success()
                DevLog.w(tag, it) { "worker: loadSession failed" }
                return failedRun(it, runAttemptCount, periodic)
            }
            currentCoroutineContext().ensureActive()
            if (!publication.isCurrentBootstrap(identity, generation)) return Result.success()
            val returnedScope = ReminderScope(session.me.id, session.activeFamilyId)
            val lease = if (capturedLease != null) {
                if (!publication.isCurrent(capturedLease) || capturedLease.scope != returnedScope) return Result.success()
                capturedLease
            } else publication.bindBootstrap(returnedScope, identity, generation) ?: return Result.success()
            // The RAW client, never `repo.api`: that one is the screens' offline read-fallback. It
            // answers a 5xx or a dead link from the vault snapshot AND marks the whole process offline,
            // so this headless poll could post reminders from a stale list, rebuild the widgets from
            // it, and raise a flag that — with no screen, so no recovery loop — nothing ever cleared,
            // leaving every later background write through `repo.api` (the CGM broadcast flush among
            // them) short-circuited on a network that was fine. The replay worker and the vault
            // refresher read through `rawApi` for the same reason.
            //
            // Bounded at the read deadline, like the session reads above: the main client has no call
            // timeout, so a trickling proxy held this run until WorkManager stopped it at 10 minutes —
            // a stop, not a verdict, so it never reached failedRun and the backoff escalated anyway.
            // The timeout is an InterruptedIOException, never a TimeoutCancellationException, which
            // failedRun would rethrow as the worker's own cancellation.
            val notes = runCatching {
                withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) { repo.rawApi.notifications(session.activeFamilyId) }
                    ?: throw java.io.InterruptedIOException("notifications timed out")
            }
                .getOrElse {
                    if (it is CancellationException) throw it
                    if (!publication.isCurrent(lease)) return Result.success()
                    DevLog.w(tag, it) { "worker: notifications fetch failed" }
                    // Before refreshWidget, never after it — see failedRun.
                    return failedRun(it, runAttemptCount, periodic)
                }
            currentCoroutineContext().ensureActive()
            if (!publication.isCurrent(lease)) return Result.success()
            // Keep the home-screen widget's snapshot fresh (upcoming events / reminders).
            // Log the failure: this used to swallow silently, which made the whole phone→watch hop
            // undiagnosable — a thrown mapper looked identical to "no watch paired". That diagnostic is
            // DEBUG-ONLY now (DevLog), and deliberately so: it is not an argument for widening the
            // channel back into release, where these arguments sit one edit away from PHI. If release
            // diagnosability for this hop is ever needed it belongs on the in-app Data & background
            // surface (`bg_job_health`), not in logcat.
            runCatching { com.dossiermd.widget.refreshWidget(applicationContext, repo, session) }
                .onFailure { DevLog.w(tag, it) { "worker: refreshWidget threw" } }
            currentCoroutineContext().ensureActive()
            if (!publication.isCurrent(lease)) return Result.success()
            val shown = repo.tokens.shownNotificationIds()
            if (!publication.isCurrent(lease)) return Result.success()
            val fresh = notes.filter { !it.read && it.id !in shown }
            if (fresh.isNotEmpty()) {
                // Resolved here, once, through the SUSPEND accessors — never the `lockMode` /
                // `biometricMode` volatiles, which are primed only by MainViewModel.restore() and are
                // therefore always false in this headless worker process (the `widgetMode` rule).
                val lockArmed = repo.tokens.lockArmed()
                if (!publication.isCurrent(lease)) return Result.success()
                val pinEnabled = repo.tokens.pinLockEnabled()
                if (!publication.isCurrent(lease)) return Result.success()
                val detail = repo.tokens.lockScreenDetailEnabled()
                if (!publication.isCurrent(lease)) return Result.success()
                val disclosure = reminderDisclosure(lockArmed || pinEnabled, detail)
                for (note in fresh) {
                    if (!publication.isCurrent(lease)) return Result.success()
                    publication.publish(note.id, lease) {
                        post(applicationContext, note, session.activeFamilyId, disclosure, lease.requestOwnerStamp)
                    }
                }
            }
            prepareOutwardPending(applicationContext, repo, session.activeFamilyId,
                com.dossiermd.data.OutwardShares.GrantOwner(session.me.id, session.me.email))
            if (!publication.isCurrent(lease)) return Result.success()
            // Timed reminders only enter the feed once due, so arm a poll for the next one — LAST,
            // because re-arming replaces this run when it is itself the wake.
            armReminderWake(applicationContext, repo, session.activeFamilyId, lease, clock = wakeClock)
            return Result.success()
        } finally { publication.unregisterPoll(job) }
    }
}

/** The background bound on one run's outward-sharing work (ADR-0061). */
internal const val OUTWARD_PENDING_BUDGET_MS = 60_000L

/**
 * ADR-0061 from the periodic poll: prepare a device-held family's pending scheduled
 * reports and emergency copies — but ONLY when this process holds the family's keys and no app
 * lock is armed (a locked phone's keys are not to be used behind its lock), and only where the
 * Data & background settings allow a background run. Never prompts, one item at a time over the
 * raw client, nothing queued; a failure waits for the next run or the next foreground.
 */
internal suspend fun prepareOutwardPending(
    context: Context,
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String,
    owner: com.dossiermd.data.OutwardShares.GrantOwner? = null,
) {
    if (!com.dossiermd.data.OutwardShares.sealsOnDevice(familyId)) return
    val locked = runCatching { repo.tokens.lockArmed() || repo.tokens.pinLockEnabled() }.getOrDefault(true)
    if (locked) return
    val wifiOnly = runCatching { repo.tokens.bgWifiOnly() }.getOrDefault(true)
    if (!com.dossiermd.data.allowBackgroundRun(wifiOnly, com.dossiermd.data.isMetered(context))) return
    runCatching {
        withTimeoutOrNull(OUTWARD_PENDING_BUDGET_MS) {
            com.dossiermd.data.OutwardShares.processPending(repo.rawApi, familyId, owner, repo.activeBaseUrl, context)
        }
    }.onFailure { if (it is CancellationException) throw it }
}

/**
 * How much of a reminder may appear on the **lock screen**.
 *
 * Pure so all four combinations can be pinned without a device — the `widgetMode` precedent, and
 * for the same reason: this is the one place that decides whether a medication name is readable
 * by anyone who picks the phone up.
 *
 * - [HIDDEN] when an app lock is armed. The reminder's content never went through that lock, so
 *   showing it on the lock screen defeats the lock entirely; `VISIBILITY_SECRET` is the only
 *   value Android honours unconditionally. SECRET still leaves the unlocked shade, so the posted
 *   copy itself is neutral too ([reminderDeliveryText]).
 * - [REDACTED] when the user turned **lock-screen detail** off — the same device-local switch
 *   that redacts a lock-screen widget (`TokenStore.lockScreenDetailEnabled`). One control, every
 *   glanceable surface. Posted with the neutral copy and no "✓ Taken" action, because
 *   `VISIBILITY_PRIVATE` alone shows everything under the system's "show all content".
 * - [FULL] otherwise, matching the product decision recorded on that switch: these surfaces are
 *   more useful showing the real thing, and the redacted mode is there for people who want it.
 *
 * Note what [FULL] does and does not mean. Every notification carries a public version either
 * way, so a user who has chosen "Hide sensitive notification content" sees "1 reminder due"
 * instead of Android's bare "Contents hidden". But `VISIBILITY_PRIVATE` does NOT redact on its
 * own — under the shipped default ("Show all") the full title still shows. Only [HIDDEN] is
 * unconditional. The residual is tracked as an issue.
 */
internal enum class LockScreenDisclosure { FULL, REDACTED, HIDDEN }

internal fun reminderDisclosure(lockArmed: Boolean, lockScreenDetail: Boolean): LockScreenDisclosure =
    when {
        lockArmed -> LockScreenDisclosure.HIDDEN
        !lockScreenDetail -> LockScreenDisclosure.REDACTED
        else -> LockScreenDisclosure.FULL
    }

/** The actual Android delivery copy, shared with the in-app reminder preview. */
fun notificationDeliveryText(n: NotificationOut): Pair<String, String> {
    val title = when (n.kind) {
        "family_history" -> "Family health update"
        "support" -> "Support replied"
        "security" -> "New sign-in to your account"
        "security_api_token" -> com.dossiermd.ui.API_TOKEN_ADDED_TITLE
        "adherence_drop" -> "Doses being missed"
        "file_blocked" -> com.dossiermd.ui.FILE_BLOCKED_TITLE
        "share_used" -> com.dossiermd.ui.SHARE_USED_TITLE
        "sharing_policy" -> com.dossiermd.ui.SHARING_POLICY_TITLE
        // A supply alert names no item and no date: nothing about the regimen on a lock screen.
        "supply_low", "supply_out" -> com.dossiermd.ui.supplyOsTitle(n.kind)
        else -> com.dossiermd.ui.securityNoticeCopy(n.kind)?.first
            ?: com.dossiermd.ui.inboxNotificationTitle(n.kind) ?: n.title ?: "Reminder"
    }
    val body = when (n.kind) {
        "support" -> "An operator replied to your support ticket."
        // Never the "Alex · date" reminder line on the lock screen: say what happened.
        "file_blocked" -> com.dossiermd.ui.FILE_BLOCKED_NOTIFICATION
        "security" ->
            "Your account was signed in from a device we haven't seen before. If this was " +
                "you, no action is needed — otherwise change your password and review your devices."
        "security_api_token" -> com.dossiermd.ui.API_TOKEN_ADDED_NOTICE
        // Account security notices: fixed copy, never a member name on the lock screen.
        "session_reuse", "twofa_enable", "twofa_disable", "twofa_reissue", "security_reset_hold",
        "security_export" ->
            com.dossiermd.ui.securityNoticeCopy(n.kind)!!.second
        "share_used" -> com.dossiermd.ui.SHARE_USED_NOTICE
        "sharing_policy" -> com.dossiermd.ui.SHARING_POLICY_NOTICE
        // Never the "Alex · date" line: a supply alert is a standing state, not a dated event.
        "supply_low", "supply_out" -> com.dossiermd.ui.SUPPLY_COPY.os_body
        // The SLOT the reminder is for, when the server sent one.
        // Delivery is still date-based — the feed is posted at whatever `ReminderWorker` tick
        // comes next, 180 minutes apart by default and a floor rather than a bound under Doze —
        // so a twice-daily medication produced TWO notifications at, say, 03:40 with identical
        // titles and identical bodies, and logging one did not clear the other. Naming the slot
        // does not fix delivery, but it makes the two distinguishable, which is the half of this
        // the user actually needs. Real per-slot delivery is an `AlarmManager.setWindow` per slot
        // per day re-armed from a boot receiver, tracked as an issue.
        else -> listOfNotNull(
            n.member_name,
            n.scheduled_for ?: n.due_on,
            n.scheduled_time?.let { slot ->
                runCatching { fmtTime(java.time.LocalTime.parse(slot)) }.getOrNull() ?: slot
            },
        ).joinToString(" · ")
    }
    return title to body
}

/**
 * The copy a reminder is DELIVERED with. Neutral whenever an app lock is configured (an armed
 * lock's `VISIBILITY_SECRET` hides the keyguard only, never the unlocked shade, and the worker keeps
 * posting after the lock deadline has passed) and when lock-screen detail is off
 * (`VISIBILITY_PRIVATE` redacts only under the system's "hide sensitive content").
 * Fixed notices keep their fixed copy; member-name bodies become "Open DossierMD to see it.";
 * item/reminder kinds become "DossierMD" / "1 reminder due".
 * TWIN: iOS Data/AppPrivacy.swift `reminderDeliveryText(lockArmed:kind:title:body:)` — byte-identical.
 */
internal fun reminderDeliveryText(lockArmed: Boolean, kind: String?, title: String, body: String): Pair<String, String> {
    if (!lockArmed) return title to body
    return when (kind) {
        "support", "security", "security_api_token", "file_blocked",
        "session_reuse", "twofa_enable", "twofa_disable", "twofa_reissue", "security_reset_hold",
        "security_export", "share_used", "sharing_policy" -> title to body
        "family_history", "adherence_drop", "inbox", "inbox_held", "supply_low", "supply_out" -> title to "Open DossierMD to see it."
        else -> "DossierMD" to "1 reminder due"
    }
}

private fun post(
    context: Context,
    n: NotificationOut,
    familyId: String,
    disclosure: LockScreenDisclosure,
    ownerStamp: String,
): Boolean {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
        PackageManager.PERMISSION_GRANTED
    ) {
        return false
    }
    NotificationManagerCompat.from(context).notify(
        n.id.hashCode(), buildReminderNotification(context, n, familyId, disclosure, ownerStamp),
    )
    return true
}

/** The notification [post] delivers; internal so `ReminderDisclosureTest` can pin what each
 *  disclosure actually puts in the shade and on the keyguard, not just the enum. */
internal fun buildReminderNotification(
    context: Context,
    n: NotificationOut,
    familyId: String,
    disclosure: LockScreenDisclosure,
    ownerStamp: String,
): android.app.Notification {
    val (fullTitle, fullBody) = notificationDeliveryText(n)
    val (title, body) = reminderDeliveryText(disclosure != LockScreenDisclosure.FULL, n.kind, fullTitle, fullBody)
    val intent = reminderTapIntent(context, n)
    val pending = PendingIntent.getActivity(
        context,
        n.id.hashCode(),
        intent,
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )
    val builder = NotificationCompat.Builder(context, CHANNEL_REMINDERS)
        .setSmallIcon(R.drawable.ic_stat_notify)
        .setContentTitle(title)
        .setContentText(body)
        .setAutoCancel(true)
        .setContentIntent(pending)
        .setPriority(NotificationCompat.PRIORITY_DEFAULT)
        .setVisibility(
            if (disclosure == LockScreenDisclosure.HIDDEN) NotificationCompat.VISIBILITY_SECRET
            else NotificationCompat.VISIBILITY_PRIVATE,
        )
        // What the lock screen shows in place of the real thing: a count, never a medication
        // name or a person. Same notification id, so the two are one entry, not two.
        .setPublicVersion(
            NotificationCompat.Builder(context, CHANNEL_REMINDERS)
                .setSmallIcon(R.drawable.ic_stat_notify)
                .setContentTitle("DossierMD")
                .setContentText("1 reminder due")
                .setAutoCancel(true)
                .setContentIntent(pending)
                .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                .build(),
        )
    // Supplement/medication reminder → a "✓ Taken" action that logs one intake in the
    // background (no app open) via SupplementActionReceiver. Gate on event_type so an
    // adherence_drop nudge or a supply alert (both carry supplement_id) doesn't get a bogus ✓ Taken.
    // Not when lock-screen detail is off: with no app lock a REDACTED reminder still reaches
    // the keyguard, and the action would log a dose for whoever picks the phone up.
    if (n.supplement_id != null && n.event_type == "supplement" && disclosure != LockScreenDisclosure.REDACTED) {
        val takeIntent = Intent(context, SupplementActionReceiver::class.java).apply {
            action = SupplementActionReceiver.ACTION_LOG_SUPPLEMENT
            // PendingIntent identity ignores extras. A later same-ID reminder must not update
            // an older owner's retained action with a new stamp or family/supplement target.
            data = android.net.Uri.Builder().scheme("dossiermd").authority("reminder-action")
                .appendPath(ownerStamp).appendPath(n.id).build()
            putExtra(SupplementActionReceiver.EXTRA_OWNER, ownerStamp)
            putExtra(SupplementActionReceiver.EXTRA_FAMILY_ID, familyId)
            putExtra(SupplementActionReceiver.EXTRA_SUPPLEMENT_ID, n.supplement_id)
            putExtra(SupplementActionReceiver.EXTRA_NOTIF_ID, n.id.hashCode())
        }
        val takePending = PendingIntent.getBroadcast(
            context,
            ("taken-" + n.id).hashCode(),
            takeIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        // Logging a dose from the lock screen needs the device unlocked first (twin: iOS
        // Reminders `.authenticationRequired`).
        builder.addAction(
            NotificationCompat.Action.Builder(R.drawable.ic_stat_notify, "✓ Taken", takePending)
                .setAuthenticationRequired(true)
                .build(),
        )
    }
    return builder.build()
}

internal fun reminderTapIntent(context: Context, n: NotificationOut): Intent =
    Intent(context, MainActivity::class.java)
        .addFlags(
            Intent.FLAG_ACTIVITY_NEW_TASK or
                Intent.FLAG_ACTIVITY_CLEAR_TOP or
                Intent.FLAG_ACTIVITY_SINGLE_TOP,
        )
        .apply {
            notificationDestinationFor(n)?.let { route ->
                putExtra(MainActivity.EXTRA_NAV_ROUTE, route)
            }
        }

/** TWIN: iOS MainViewModel adoption/pollNow. Cancellation drain completes before this call;
 *  the final check serializes both enqueues against a subsequent retirement. */
suspend fun resumeReminderPolling(context: Context, repo: DossierMDRepository, lease: ReminderLease) = withContext(Dispatchers.IO) {
    val settings = repo.tokens.backgroundSettingsBlocking()
    repo.tokens.reminderPublication.withLease(lease) {
        Reminders.scheduleReminderPoll(context, settings)
        Reminders.pollNow(context)
    }
    Unit
}
