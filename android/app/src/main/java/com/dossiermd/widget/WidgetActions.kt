package com.dossiermd.widget

import android.content.Context
import android.os.SystemClock
import androidx.glance.GlanceId
import androidx.glance.action.ActionParameters
import androidx.glance.action.actionParametersOf
import androidx.glance.appwidget.action.actionRunCallback
import androidx.glance.action.Action
import androidx.glance.appwidget.action.ActionCallback
import com.dossiermd.DossierMDApp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.LoginEndedException
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.RefusedForReviewException
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.headlessToast
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.hydrationMeasuredAt
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withTimeoutOrNull

/**
 * The widgets' write actions — log a glass of water, tick a dose off.
 *
 * These run in the **app** process (Glance dispatches `ActionCallback` to the receiver's process),
 * not the widget host, so they can reach the repository and the network. That is what makes a
 * one-tap home-screen log possible at all; the precedent is `notify/SupplementActionReceiver`,
 * whose "✓ Taken" notification action does the same thing from a notification.
 *
 * Four rules hold here and should keep holding:
 *
 *  1. **Write through the repository wrappers, never `api` directly.** `logMeasurement` /
 *     `logSupplementIntake` stamp a capture-time timestamp and queue the write for idempotent
 *     replay when the phone is offline. A widget tap in a lift must not
 *     be silently lost.
 *  2. **A locked app writes nothing.** With biometric/PIN armed and no session there is no token,
 *     and — more importantly — the person tapping may not be the owner. The home screen still shows
 *     the last values then, but its buttons open the app, which asks for the unlock; a tap on a
 *     button drawn just before the lock fell due does nothing.
 *  3. **Only ever ADD.** No widget action deletes, edits or overrides anything. An accidental
 *     pocket-tap should cost the user one extra glass of water in the log, never a lost reading.
 *  4. **Every tap that tried to write is answered.** The widget has no screen, so the answer is
 *     the rebuilt tile when that lands — a dose counted into the cached one when it does not — and
 *     otherwise the same application-context toast `quickLog` posts for a tap it captured offline:
 *     "Logged" when a synced write's rebuild did not land in time, "Couldn't log" when the write
 *     reached neither the server nor the offline queue. These
 *     writes used to sit in `runCatching`, so a refused tap re-rendered the unchanged tile and said
 *     nothing — and nothing ever reports success for a write that is in neither place.
 */

private val KEY_SUPPLEMENT = ActionParameters.Key<String>("supplement_id")
private val KEY_AMOUNT = ActionParameters.Key<Int>("amount_ml")

/** What a tap says when its write reached neither the server nor the offline queue. */
internal const val WATER_NOT_LOGGED = "Couldn't log water — open DossierMD to try again"
internal const val DOSE_NOT_LOGGED = "Couldn't log that dose — open DossierMD to try again"

/** What a SYNCED tap says when the tile could not be rebuilt in time to show it. */
internal const val LOGGED_WIDGET_BEHIND = "Logged — the widget will catch up on the next sync"

/** Whether a widget tap is allowed to write right now — [canWriteFromWidget], read from the
 *  same suspend accessors the widget's render policy uses. Fails closed. */
private suspend fun writable(context: Context): Boolean = runCatching {
    val repo = (context.applicationContext as DossierMDApp).repository
    val tokens = repo.tokens
    canWriteFromWidget(
        lockArmed = tokens.biometricEnabled() || tokens.pinLockEnabled(),
        hasSession = repo.hasSession(),
        lockDueAtMs = tokens.lockDueAtMs(),
        lockDeadline = tokens.widgetLockDeadline(),
        clock = com.dossiermd.data.lockClock(context),
    )
}.getOrDefault(false)

/** The login a tap belongs to, read before anything else it does. */
private fun loginOf(context: Context): Int =
    (context.applicationContext as DossierMDApp).repository.tokens.loginGeneration()

/** Log one quick-add of water against the snapshot's member. */
class LogWaterAction : ActionCallback {
    override suspend fun onAction(
        context: Context,
        glanceId: GlanceId,
        parameters: ActionParameters,
    ) {
        val ml = parameters[KEY_AMOUNT] ?: return
        val login = loginOf(context)
        if (!writable(context)) return
        val snap = snapshotOf(context)
        if (snap.familyId.isBlank() || snap.memberId.isBlank()) return
        val repo = (context.applicationContext as DossierMDApp).repository
        val formatContext = repo.applyStoredDisplayPrefs()
        // No re-entry guard, deliberately — see [WidgetDoseGuard] for why water is exempt.
        // One key per tap, minted before the write: every attempt and replay of THIS tap shares it.
        val idempotencyKey = java.util.UUID.randomUUID().toString()
        val outcome = attemptWrite(context, login, WATER_NOT_LOGGED) {
            repo.logMeasurement(
                snap.familyId,
                MeasurementCreate(
                    member_id = snap.memberId,
                    metric_type = "other",
                    custom_metric = "hydration",
                    unit = "ml",
                    value = ml.toDouble(),
                    // Same anchoring as the in-app quick-log: midday of today clamped to now,
                    // so the reading files under today and is never rejected as future-dated.
                    measured_at = hydrationMeasuredAt(com.dossiermd.ui.todayAt(System.currentTimeMillis(), formatContext), context = formatContext),
                    source = "manual",
                ),
                // Headless: a widget tap has no screen to put the in-place receipt on, so this
                // is one of the two callers that still ask for the system confirmation — and a
                // process with no screen has no recovery loop to clear an offline latch.
                confirmOffline = true,
                headless = true,
                idempotencyKey = idempotencyKey,
                awaitSync = true,
                dayLogZone = com.dossiermd.ui.displayZone(formatContext),
            )
        }
        refreshAfterWrite(context, login, outcome)
    }
}

/** Log one intake of a specific supplement/medication — the checklist's tap-to-tick. */
class LogDoseAction : ActionCallback {
    override suspend fun onAction(
        context: Context,
        glanceId: GlanceId,
        parameters: ActionParameters,
    ) {
        val supplementId = parameters[KEY_SUPPLEMENT]?.takeIf { it.isNotBlank() } ?: return
        val login = loginOf(context)
        if (!writable(context)) return
        val snap = snapshotOf(context)
        if (snap.familyId.isBlank()) return
        val repo = (context.applicationContext as DossierMDApp).repository
        // The second half of a double-tap arrives here only after this tap releases the
        // broadcast, so the guard is held across the rebuild too, not just the write.
        if (!WidgetDoseGuard.begin(supplementId)) return
        var served = false
        // One key per tap, minted before the write: every attempt and replay of THIS tap shares it.
        val idempotencyKey = java.util.UUID.randomUUID().toString()
        try {
            val outcome = attemptWrite(context, login, DOSE_NOT_LOGGED) {
                try {
                    repo.logSupplementIntake(
                        snap.familyId,
                        supplementId,
                        SupplementIntakeCreate(source = "manual"),
                        // Headless, as above: the checklist tick happens on the home screen.
                        confirmOffline = true,
                        headless = true,
                        idempotencyKey = idempotencyKey,
                        awaitSync = true,
                    )
                } catch (e: RefusedForReviewException) {
                    served = true // Kept for review: a double-tap must not keep the dose twice.
                    throw e
                }
            }
            // SAVED_OFFLINE is served: the dose is durable in the queue and will replay.
            if (outcome != null) served = true
            refreshAfterWrite(context, login, outcome) { snap, answeredAt -> snap.withDoseLogged(supplementId, answeredAt) }
        } finally {
            WidgetDoseGuard.finish(supplementId, served)
            // The day's later alarms were saved before this dose. After the rebuild, so the tap
            // shows on the widget first.
            if (served) com.dossiermd.notify.pollForSession(context, repo)
        }
    }
}

/**
 * Run one widget write; null means there is nothing to count: it reached neither the server nor the
 * offline queue, and the tap says so ([failure]), or the server refused an entry the queue keeps for
 * review, and `quickLog` has said that.
 *
 * `quickLog` captures what means "we couldn't reach DossierMD" (`OfflinePolicy.isUnreachable`), so
 * what arrives here is DossierMD refusing the write (a 4xx — the supplement was deleted on another
 * device, a validation error), a rejected session, or a capture that could not be made. Whatever
 * it is, the tap says so. A cancellation is rethrown: `quickLog` has already queued the entry on
 * that path. Once [login] has ended the tap says nothing: whoever is looking did not make it.
 */
private suspend fun attemptWrite(
    context: Context,
    login: Int,
    failure: String,
    write: suspend () -> QuickLogOutcome,
): QuickLogOutcome? =
    try {
        write()
    } catch (e: CancellationException) {
        throw e
    } catch (_: RefusedForReviewException) {
        null
    } catch (e: Exception) {
        if (loginOf(context) == login) headlessToast(context, failure)
        null
    }

/**
 * Rebuild the snapshot from the server so the tap's effect is visible — on a budget.
 *
 * The server owns `doses_today` and the day's hydration total, so the tile is rebuilt from it when
 * it can be. When it cannot — the rebuild ran out of budget or could not read the day, or the write
 * was captured offline and there is no server to ask — [countLocally] folds the tap into the cached
 * snapshot before the widgets re-render from it. Re-rendering the cache unchanged left
 * "○ Metformin" on the tile, still bound to log it, beside a dose that had just been logged; the
 * server does not dedupe intakes, so the next deliberate tap on it recorded the dose twice. The count
 * is marked with when the write was answered ([WidgetSnapshot.localDoses]): a rebuild that began
 * before then may have read the doses before the write, and keeps it; the next one that began after
 * replaces it with the server's (the `applyGlucoseReading` precedent). Water is
 * not counted in: an extra glass is the cost rule 3 accepts, and its total is pre-rendered in units
 * the tap does not know.
 *
 * **Bounded, because this runs inside the broadcast.** Glance holds the receiver's `goAsync()`
 * PendingResult until `onAction` returns, and the session load plus the rebuild are about eleven
 * sequential reads over the raw client — no vault fallback, no known-offline short-circuit. On a
 * network that associates but never routes they held the broadcast until the system declared a
 * background ANR, and because manifest broadcasts are served one at a time, the next tap queued
 * behind it. [OfflinePolicy.SESSION_DEADLINE_MS] is the same decision the unlock makes — how long
 * to wait for the network before settling for the local copy — and with the write's own
 * [OfflinePolicy.WRITE_DEADLINE_MS] ahead of it keeps a whole tap near the ~10 s a receiver is
 * expected to finish in, far inside the 60 s background-broadcast limit (Glance's intent is not
 * `FLAG_RECEIVER_FOREGROUND`). It is not stretched to what a broadcast could afford: the local count
 * answers the tap when the rebuild misses, and every second held is a second the next tap waits.
 *
 * **Skipped after an offline capture.** That write just proved the server unreachable, and the
 * server's snapshot could not show a queued entry anyway; asking again only held the broadcast.
 *
 * When a SYNCED write's rebuild does not land, the tap also says "Logged" itself: the local count
 * cannot show all a rebuild would (a twice-daily row stays due after its first dose; water is not
 * counted at all), and a tile that looks unchanged after a write that worked invites the second tap.
 */
private suspend fun refreshAfterWrite(
    context: Context,
    login: Int,
    outcome: QuickLogOutcome?,
    countLocally: (WidgetSnapshot, Long) -> WidgetSnapshot = { snap, _ -> snap },
) {
    val repo = (context.applicationContext as? DossierMDApp ?: return).repository
    try {
        repo.tokens.duringLogin(login) { refreshAfterWriteNow(context, repo, outcome, countLocally) }
    } catch (_: LoginEndedException) {
        // Signed out meanwhile: the sign-out cleared the widgets, and nothing goes back on them.
    }
}

private suspend fun refreshAfterWriteNow(
    context: Context,
    repo: DossierMDRepository,
    outcome: QuickLogOutcome?,
    countLocally: (WidgetSnapshot, Long) -> WidgetSnapshot,
) {
    // Before the rebuild, after the write: a snapshot stamped from here on was read after it landed.
    val rebuildFrom = System.currentTimeMillis()
    // A local capture has no server verdict yet. Release the broadcast and repaint the cache;
    // the repository owns sending/replay under the capture's original key.
    val refreshed = outcome == QuickLogOutcome.SYNCED &&
        withTimeoutOrNull(OfflinePolicy.SESSION_DEADLINE_MS) {
            try {
                // False when it ran but published nothing (the day could not be read).
                refreshWidget(context, repo, repo.loadSession(background = true))
            } catch (e: CancellationException) {
                // The deadline — withTimeoutOrNull turns it into null. Never swallowed here, or
                // the rest of the rebuild would run on as if the budget had not expired.
                throw e
            } catch (e: Exception) {
                false
            }
        } == true
    if (refreshed) return
    val cached = runCatching { WidgetSnapshot.parse(repo.tokens.widgetSnapshot()) }.getOrNull()
    // A null from withTimeoutOrNull does not mean nothing was published: the deadline can fire after
    // the rebuild stored the server's snapshot (its publishing tail swallows the cancellation), and
    // that snapshot already counts a synced dose — counted again, a twice-daily regimen read as done
    // after its first dose. A rebuild reads the server only, stamps what it stores with when it began
    // and reads the medications first, so a stamp from `rebuildFrom` on was read after this write
    // landed, and an earlier one — a rebuild already running when the dose was tapped — before it
    // returned. Only a medications read that crossed the write's answer in flight falls between the
    // two. A queued write is never in one. A stamp later than now is a clock that was set back, not
    // a rebuild that read the write.
    val landed = outcome == QuickLogOutcome.SYNCED &&
        (cached?.syncedAt ?: 0L) in rebuildFrom..System.currentTimeMillis()
    if (!landed) {
        if (outcome == QuickLogOutcome.SYNCED) headlessToast(context, LOGGED_WIDGET_BEHIND)
        // A write that reached neither the server nor the queue has nothing to count.
        if (outcome != null && cached != null) {
            val counted = countLocally(cached, rebuildFrom)
            if (counted != cached) runCatching { repo.tokens.setWidgetSnapshot(counted.toJson()) }
        }
    }
    // A sign-out blanks the watch itself; this push must not put the last figures back after it.
    val work = currentCoroutineContext()
    runCatching { refreshWidgetsNow(context) { work.isActive } }
}

/**
 * Which supplements a widget tap may log right now — the widget-side counterpart of the
 * notification path's [com.dossiermd.notify.TakenActionGuard], keyed on the supplement id rather
 * than a notification id, with the same two windows:
 *
 *  * **In flight** — a tap while one for the same supplement is still running is dropped.
 *  * **Just served** — a served supplement refuses taps for [REPEAT_WINDOW_MS], measured from the
 *    moment the tap RELEASED the broadcast. That is when a queued second tap is delivered: manifest
 *    broadcasts are served one at a time, so the second half of a double-tap is not dropped by the
 *    system but held until the first finishes — rebuild included — and then logged a second dose.
 *    A window stamped when the write landed could already be spent by then.
 *
 * A tap that logged nothing is released at once — the retry is the point. Memory is bounded by
 * time and by [MAX_REMEMBERED], so a held id can only ever allow one extra write, never wedge a
 * row shut (the notification guard's history).
 *
 * **Water is deliberately not guarded.** Every "+250 ml" is a glass of its own, and rule 3 above
 * prefers an extra glass to a lost one: a queued second water tap is a second glass the user asked
 * for. A dose row names ONE scheduled intake, and a second record of it is a wrong adherence figure;
 * the cost of the window is only that a deliberate second dose of the same thing within
 * [REPEAT_WINDOW_MS] has to be tapped again.
 */
internal val WidgetDoseGuard = RepeatTapGuard<String>()

/**
 * The two-window repeat-tap guard behind both headless dose paths — [WidgetDoseGuard] (supplement
 * id) and [com.dossiermd.notify.TakenActionGuard] (notification id). One implementation, so the
 * windows and the eviction order cannot drift apart; the rationale for each caller is on its
 * declaration.
 */
internal class RepeatTapGuard<K> {
    /** How long a served key keeps refusing taps — longer than any double-tap, shorter than any
     *  real gap between two doses of the same thing or two posts of the same reminder. */
    val REPEAT_WINDOW_MS = 10_000L

    /** Far more keys than one checklist or reminder tick shows; the oldest memory is dropped. */
    val MAX_REMEMBERED = 16

    private val inFlight = mutableSetOf<K>()

    /** Insertion-ordered, so the oldest memory is the one that falls off in [finish]. */
    private val servedAt = LinkedHashMap<K, Long>()

    /** True when this tap may write; false while one is in flight or was just served. */
    @Synchronized
    fun begin(key: K, nowMs: Long = SystemClock.elapsedRealtime()): Boolean {
        val served = servedAt[key]
        if (served != null && nowMs - served < REPEAT_WINDOW_MS) return false
        return inFlight.add(key)
    }

    /** Release the in-flight slot; [served] additionally starts the repeat window. */
    @Synchronized
    fun finish(key: K, served: Boolean, nowMs: Long = SystemClock.elapsedRealtime()) {
        inFlight.remove(key)
        if (!served) return
        // Remove first: a plain put keeps a re-served key in its OLD place, so it would be the
        // next one evicted despite being the newest memory.
        servedAt.remove(key)
        servedAt[key] = nowMs
        if (servedAt.size > MAX_REMEMBERED) servedAt.remove(servedAt.keys.first())
    }
}

private suspend fun snapshotOf(context: Context): WidgetSnapshot =
    WidgetSnapshot.parse(
        runCatching {
            (context.applicationContext as DossierMDApp).repository.tokens.widgetSnapshot()
        }.getOrNull(),
    )

/** Action builders used by the composables. */
fun logWaterAction(ml: Int): Action =
    actionRunCallback<LogWaterAction>(actionParametersOf(KEY_AMOUNT to ml))

fun logDoseAction(supplementId: String): Action =
    actionRunCallback<LogDoseAction>(actionParametersOf(KEY_SUPPLEMENT to supplementId))
