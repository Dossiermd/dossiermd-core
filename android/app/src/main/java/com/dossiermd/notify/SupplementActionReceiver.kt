package com.dossiermd.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationManagerCompat
import com.dossiermd.DossierMDApp
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.widget.RepeatTapGuard
import com.dossiermd.widget.canWriteFromWidget
import java.time.Instant
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/**
 * Handles the "✓ Taken" action on a supplement-reminder notification: logs one intake for
 * the carried supplement in the BACKGROUND (no app open), then dismisses the notification.
 *
 * Registered NOT-exported (only our own PendingIntent, built in [post], can fire it). Uses the
 * repository the [DossierMDApp] already holds; the OkHttp auth interceptor attaches the stored
 * bearer token, so the call authenticates without opening the app. If the biometric lock is
 * armed / we're logged out there's no usable token — we no-op and leave the notification, so
 * tapping its body still opens the app. Logging the intake satisfies the day server-side, so the
 * reminder self-clears from the feed and won't re-post.
 *
 * **The notification is cancelled only once the dose is actually recorded.** It used to be
 * cancelled first, as a double-log guard, which meant a tap that could NOT be served destroyed
 * the only affordance the reminder had: with an app lock armed the tokens live in memory alone,
 * so after the process dies `hasSession()` is false — the normal state for a background reminder
 * — and the tap dismissed the notification, logged nothing, said nothing, and `ReminderWorker`
 * never re-posts it because the id is already in `shownNotificationIds`. The dose was lost from
 * adherence with no trace. The double-log window that ordering protected is now covered by
 * [TakenActionGuard] instead.
 */
class SupplementActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != ACTION_LOG_SUPPLEMENT) return
        val notifId = intent.getIntExtra(EXTRA_NOTIF_ID, 0)
        val familyId = intent.getStringExtra(EXTRA_FAMILY_ID).orEmpty()
        val supplementId = intent.getStringExtra(EXTRA_SUPPLEMENT_ID).orEmpty()
        if (familyId.isBlank() || supplementId.isBlank()) return
        val now = Instant.now()
        val app = context.applicationContext as? DossierMDApp ?: return
        val repo = app.repository
        // TWIN: iOS NotificationDelegate captures bound/cold-start/rejected ownership BEFORE Task
        // dispatch. Never infer authority from current tokens inside the queued coroutine.
        val publication = repo.tokens.reminderPublication
        val owner = publication.captureActionOwner(familyId, intent.getStringExtra(EXTRA_OWNER))
        if (!publication.isCurrent(owner)) return

        // Re-entry guard, replacing the old cancel-first ordering: a second tap while the first
        // is still in flight — or moments after it was served — is dropped rather than logged
        // twice. See [TakenActionGuard]: it always releases, on every path.
        if (!TakenActionGuard.begin(notifId)) return

        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            var recorded = false
            try {
                // Locked / logged out → no usable token. Leave the notification standing so the
                // body tap still opens the app and the dose can be logged there.
                if (!canWriteFromWidget(
                        lockArmed = repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled(),
                        hasSession = repo.hasSession(),
                        lockDueAtMs = repo.tokens.lockDueAtMs(),
                        lockDeadline = repo.tokens.widgetLockDeadline(),
                        clock = com.dossiermd.data.lockClock(context),
                    )) return@launch
                if (!publication.withActionOwner(owner) {}) return@launch
                // The dose is filed on the day the notice was for, so a tap on yesterday's is not one more today;
                // when it was taken is then not known. A notice shown ahead of its day is a dose taken now.
                // The stored account zone: a tap can start this process, before any screen has set it.
                val today = com.dossiermd.ui.todayAt(now.toEpochMilli(), repo.storedDisplayContext())
                val dueOn = intent.getStringExtra(EXTRA_DUE_ON)?.takeIf { it <= today }
                val takenAt = if (dueOn != null && dueOn < today) null else now.toString()
                // SAVED_OFFLINE counts as recorded: the intake is durable in the encrypted queue
                // and will replay. Only an outright failure — a 4xx because the supplement was
                // deleted on another device, a 5xx mid-deploy — leaves the reminder unserved,
                // and then the notification must survive so the user can try again.
                // One key per tap, minted before the write: its capture and replay share it.
                val idempotencyKey = java.util.UUID.randomUUID().toString()
                recorded = runCatching {
                    // Headless: there is no screen to show the in-place receipt on, so this
                    // caller asks for the system toast, and there is no recovery loop to clear an
                    // offline latch.
                    repo.logSupplementIntake(
                        familyId,
                        supplementId,
                        SupplementIntakeCreate(taken_on = dueOn, taken_at = takenAt, source = "manual",
                            reminder_time = intent.getStringExtra(EXTRA_REMINDER_TIME),
                            reminder_on = intent.getStringExtra(EXTRA_DUE_ON)),
                        confirmOffline = true,
                        headless = true,
                        idempotencyKey = idempotencyKey,
                    )
                }.isSuccess
            } finally {
                if (recorded) publication.withActionOwner(owner) {
                    NotificationManagerCompat.from(context).cancel(notifId)
                    // The day's later alarms were saved before this dose.
                    runCatching { Reminders.pollNow(context) }
                }
                // Released on EVERY path, served or not — an id held forever is a tap that one
                // day does nothing at all (see [TakenActionGuard]).
                TakenActionGuard.finish(notifId, served = recorded)
                pending.finish()
            }
        }
    }

    companion object {
        const val ACTION_LOG_SUPPLEMENT = "com.dossiermd.LOG_SUPPLEMENT"
        const val EXTRA_FAMILY_ID = "family_id"
        const val EXTRA_SUPPLEMENT_ID = "supplement_id"
        const val EXTRA_DUE_ON = "due_on"
        const val EXTRA_REMINDER_TIME = "reminder_time"
        const val EXTRA_OWNER = "mm_reminder_owner"
        const val EXTRA_NOTIF_ID = "notif_id"
    }
}

/**
 * Which notification ids the "✓ Taken" action may serve right now.
 *
 * Two windows, kept apart because they fail in opposite directions:
 *
 *  * **In flight** — a second tap while the first write is still running is dropped, which is the
 *    job the old cancel-first ordering used to do. Every [begin] has a [finish] in a `finally`, so
 *    an id is never held past its own write.
 *  * **Just served** — a served id is remembered for [REPEAT_WINDOW_MS] and then forgotten.
 *    Releasing a served id immediately would re-open the double-log window, because what protects
 *    a served notification from a second tap is that it was cancelled, and cancellation is not
 *    instant: an offline tap is durable in the write queue within milliseconds, well inside both a
 *    human double-tap and the shade's removal animation, and the second broadcast would then
 *    record a second dose. The window is far longer than any double-tap and far shorter than the
 *    hours-apart reminder tick that could legitimately re-post the same id.
 *
 * Both windows RELEASE, and that is the point. The guard used to be one set that a served id
 * entered and never left: it grew for the life of the process, and — worse — ids are derived
 * (`notification.id.hashCode()`), so a re-post or a hash collision landed on a held id and the
 * action then silently did nothing at all, logging nothing, cancelling nothing and saying nothing.
 * A tap that vanishes is the exact failure this receiver exists to prevent, so memory here is
 * bounded by time AND by [MAX_REMEMBERED]; evicting the oldest memory can only ever allow one
 * extra write, never wedge an id shut.
 */
internal val TakenActionGuard = RepeatTapGuard<Int>()
