package com.dossiermd.notify

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.dossiermd.DossierMDApp
import com.dossiermd.MainActivity
import com.dossiermd.R
import com.dossiermd.widget.refreshMeasurements
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

const val CHANNEL_CGM_LIVE = "cgm_live"

/** Low-importance channel for the ongoing "syncing glucose" notification. */
fun ensureCgmLiveChannel(context: Context) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
        val ch = NotificationChannel(
            CHANNEL_CGM_LIVE,
            "Live glucose sync",
            NotificationManager.IMPORTANCE_LOW,
        ).apply { description = "Shown while glucose is being pulled continuously." }
        context.getSystemService(NotificationManager::class.java).createNotificationChannel(ch)
    }
}

/**
 * Opt-in foreground service that pulls LibreView faster than WorkManager's 15-minute periodic
 * floor, for users with no app broadcasting `glucodata.Minute` to receive instead.
 *
 * **Off by default.** A permanent notification and a poll loop are a real battery cost, so this is
 * only ever running because the user asked for it in Integrations.
 *
 * A wake lock covers each check, so that one that has begun also finishes with the screen off. It
 * does not cover the wait between checks: a phone kept awake day and night drains its battery, and
 * Google Play ranks apps down for it. `delay()` stands still while the phone sleeps, so a check can
 * come later than the interval. The Integrations card says so.
 */
class CgmLiveService : Service() {
    private var job: Job? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startForeground(NOTIF_ID, buildNotification())

        if (job?.isActive != true) {
            job = scope.launch {
                val app = applicationContext as? DossierMDApp ?: return@launch
                val repo = app.repository
                while (isActive) {
                    val minutes = runCatching { repo.tokens.cgmLiveIntervalMin() }.getOrDefault(5)
                    val awake = getSystemService(PowerManager::class.java)
                        .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "dossiermd:cgm-live")
                    awake.acquire(CHECK_AWAKE_MS)
                    runCatching {
                        repo.tokens.duringLogin {
                            if (runCatching { repo.hasSession() }.getOrDefault(false)) {
                                val session = runCatching { repo.loadSession(background = true) }.getOrNull()
                                if (session != null) {
                                    val result = runCatching { repo.syncCgm(session) }.getOrNull()
                                    // Same rule as CgmSyncWorker: only pay for the glance refresh when a
                                    // reading actually arrived.
                                    if (result != null && result.created > 0) {
                                        runCatching { refreshMeasurements(applicationContext, repo, session) }
                                    }
                                }
                            }
                            // The heartbeat is how CgmSyncWorker knows to stand down. We deliberately do
                            // NOT cancel that worker: cancelled periodic work does not survive a reboot,
                            // so between a reboot and the next app open there would be nothing polling at
                            // all — worse than the double-poll it avoids. A stale heartbeat (process
                            // death, where onDestroy never runs) simply lets the worker resume.
                            runCatching { repo.tokens.setCgmLiveHeartbeat(System.currentTimeMillis()) }
                        }
                    }
                    if (awake.isHeld) awake.release()
                    delay(minutes.coerceIn(1, 60) * 60_000L)
                }
            }
        }
        // NOT_STICKY for the same reason as GpsRecorderService: a sticky restart after process
        // death would re-show an ongoing "syncing" notification in a process with no session yet.
        // The real self-heal is MainViewModel.scheduleDeviceSyncs() at next app start.
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        job?.cancel()
        job = null
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun buildNotification(): Notification {
        ensureCgmLiveChannel(this)
        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, CHANNEL_CGM_LIVE)
            .setSmallIcon(R.drawable.ic_stat_notify)
            .setContentTitle("Live glucose sync")
            .setContentText("DossierMD is keeping your glucose up to date")
            .setOngoing(true)
            .setContentIntent(open)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    companion object {
        private const val NOTIF_ID = 4712

        /** The most one check may keep the phone awake. */
        private const val CHECK_AWAKE_MS = 3 * 60_000L

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, CgmLiveService::class.java))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, CgmLiveService::class.java))
        }
    }
}
