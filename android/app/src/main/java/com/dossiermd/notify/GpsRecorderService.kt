package com.dossiermd.notify

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.dossiermd.DevLog
import com.dossiermd.MainActivity
import com.dossiermd.R
import com.dossiermd.data.RoutePoint
import com.dossiermd.ui.CHECKPOINT_INTERVAL_MS
import com.dossiermd.ui.PendingTrackStore
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

const val CHANNEL_RECORDING = "recording"

/** The low-importance channel for the ongoing "recording your route" notification. */
fun ensureRecorderChannel(context: Context) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
        val ch = NotificationChannel(
            CHANNEL_RECORDING,
            "Activity recording",
            NotificationManager.IMPORTANCE_LOW,
        ).apply { description = "Shown while a run or ride is being recorded." }
        context.getSystemService(NotificationManager::class.java).createNotificationChannel(ch)
    }
}

/**
 * Shared recording state the [GpsRecorderService] writes and the Exercise UI observes. There is
 * one active recording at a time. Points accumulate in [points]; the UI computes distance/time
 * from them (twin math in ExerciseScreen.kt), builds a WorkoutSessionCreate with the route, and
 * clears here. Nothing leaves the device except the finished route the user chooses to save.
 */
object RouteRecorder {
    val points = mutableStateListOf<RoutePoint>()
    var recording by mutableStateOf(false)
        private set
    var paused by mutableStateOf(false)
        private set
    var startedAtMs by mutableStateOf(0L)
        private set

    var activity = "running"
        private set

    /** The person on screen when recording started. */
    var memberId = ""
        private set

    /** Finish or Discard is under way: no further checkpoint may be written. */
    @Volatile var closing = false

    fun begin(memberId: String, activity: String = "running") {
        points.clear()
        this.memberId = memberId
        this.activity = activity
        closing = false
        startedAtMs = System.currentTimeMillis()
        recording = true
        paused = false
    }

    fun addFix(loc: Location) {
        if (!recording || paused) return
        points.add(
            RoutePoint(
                lat = loc.latitude,
                lng = loc.longitude,
                ele = if (loc.hasAltitude()) loc.altitude else null,
                t = System.currentTimeMillis() / 1000.0,
            ),
        )
    }

    fun pauseTo(p: Boolean) {
        paused = p
    }

    fun finish() {
        recording = false
        paused = false
        closing = false
    }

    fun discard() {
        recording = false
        paused = false
        closing = false
        points.clear()
    }
}

/** Foreground-location service that streams GPS fixes into [RouteRecorder] while a run/ride is
 *  recorded. Uses the framework LocationManager (no Google Play Services dependency). */
class GpsRecorderService : Service() {
    private var lm: LocationManager? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var checkpoint: Job? = null
    private var lastCheckpointMs = SystemClock.elapsedRealtime()
    private val listener = LocationListener { loc ->
        RouteRecorder.addFix(loc)
        checkpointIfDue()
    }

    /** Keep the route on disk as it grows, in case the process dies. Driven by the fixes, not a
     *  timer: a timer stops while the phone sleeps, and without a fix there is nothing new. */
    private fun checkpointIfDue() {
        val now = SystemClock.elapsedRealtime()
        if (now - lastCheckpointMs < CHECKPOINT_INTERVAL_MS || checkpoint?.isActive == true) return
        lastCheckpointMs = now
        checkpoint = scope.launch {
            try {
                PendingTrackStore.checkpoint(applicationContext)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // The recording goes on in memory; the next checkpoint tries again.
                DevLog.w("GpsRecorder") { "route checkpoint failed: ${e.javaClass.simpleName}" }
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startForeground(NOTIF_ID, buildNotification())
        val manager = getSystemService(Context.LOCATION_SERVICE) as LocationManager
        lm = manager
        if (
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED
        ) {
            try {
                // ~2 s / 3 m cadence: enough for a smooth track without draining the battery.
                manager.requestLocationUpdates(LocationManager.GPS_PROVIDER, 2000L, 3f, listener)
            } catch (_: SecurityException) {
                // Permission revoked between the UI check and here — the UI stays in a
                // no-fixes state and the user can stop.
            }
        }
        // NOT_STICKY: after process death the in-memory RouteRecorder state is gone (the last
        // checkpoint is offered on the Exercise screen instead), so a
        // sticky restart would only show an ongoing "Recording your route" notification
        // whose fixes are all dropped (recording=false) — a zombie recorder.
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        lm?.removeUpdates(listener)
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun buildNotification(): Notification {
        ensureRecorderChannel(this)
        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, CHANNEL_RECORDING)
            .setSmallIcon(R.drawable.ic_stat_notify)
            .setContentTitle("Recording your route")
            .setContentText("DossierMD is tracking your run/ride")
            .setOngoing(true)
            .setContentIntent(open)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    companion object {
        private const val NOTIF_ID = 4711

        fun start(context: Context) {
            ContextCompat.startForegroundService(
                context,
                Intent(context, GpsRecorderService::class.java),
            )
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, GpsRecorderService::class.java))
        }
    }
}
