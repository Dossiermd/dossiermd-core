package com.dossiermd.data.offline

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Handler
import android.os.Looper
import com.dossiermd.ui.OfflineState

/**
 * A cancellable delayed call — the one seam [ConnectivityMonitor] needs to be testable without a
 * real wall-clock wait. Defaulted at the constructor so no call site changes; the returned lambda
 * cancels the pending call if it has not already run.
 */
internal fun interface GraceScheduler {
    fun schedule(delayMs: Long, action: () -> Unit): () -> Unit
}

/**
 * Whether the platform holds a default network it has VALIDATED — the cold start's pre-check:
 * [com.dossiermd.ui.MainViewModel]'s restore skips its session attempt when this is false
 * and opens from the vault at once, instead of spending [OfflinePolicy.SESSION_DEADLINE_MS] on a
 * socket the phone already knows goes nowhere (measured: ~4 s of a cold start with no signal).
 *
 * The same test [ConnectivityMonitor] applies, read once rather than listened to. Only ever a
 * reason to skip ONE attempt — it never ends a session, and recovery still retries on its own
 * clock. A platform that will not answer reads as `true`: then the attempt runs, as it did before
 * this check existed.
 */
internal fun hasValidatedNetwork(context: Context): Boolean = runCatching {
    val manager = context.getSystemService(ConnectivityManager::class.java) ?: return@runCatching true
    val network = manager.activeNetwork ?: return@runCatching false
    manager.getNetworkCapabilities(network)
        ?.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED) == true
}.getOrDefault(true)

/**
 * The other half of [RecoveryNetworkMonitor]: losing the default network is the one connectivity
 * event the app can act on the instant it happens.
 *
 * Without it, [OfflineState.offline] is discovered only by a read that failed or ran out of time,
 * so walking out of coverage with the app open costs a socket timeout **per read** — 20 s on a
 * vaulted one, 20-40 s on one that is not vaulted — before the saved snapshot is shown at all.
 * The platform already knows; this is the app listening.
 *
 * Deliberately asymmetric, and that asymmetry is the whole design:
 *
 *  - losing the network, or holding one the system has **not validated** (the hotel / hospital
 *    Wi-Fi that associates but never routes), marks the app offline. Reads then come straight
 *    from the vault and writes go straight to the queue.
 *  - an unvalidated network is given a **grace window** first ([UNVALIDATED_GRACE_MS]), because
 *    "not validated yet" is the normal state of a network that has only just appeared:
 *    `registerDefaultNetworkCallback` delivers `onAvailable` and the first `onCapabilitiesChanged`
 *    *before* validation finishes (a second or two on a cellular hand-off, longer on Wi-Fi).
 *    Marking offline there was wrong and expensive: nothing re-reads the network to undo it —
 *    leaving offline comes only from the recovery job's 2 s → 30 s backoff, through the exit
 *    dwell of `OfflineState.markReachable` — so every hand-off
 *    showed "Offline · saved …" and stale data to a user with four bars. The hotel Wi-Fi still
 *    ends up offline, just once the window has passed instead of instantly.
 *  - a network coming back **never** marks it online. A return is a hint to retry, never proof the
 *    server is reachable — leaving offline stays owned by the recovery job
 *    ([com.dossiermd.ui.MainViewModel.requestRecovery]) and by a read that actually answered,
 *    both through `OfflineState.markReachable`, exactly as [RecoveryNetworkMonitor]'s own comment
 *    says. (`OfflineState.markOnline` is the authoritative clear: a sign-in, unlock or sign-out.)
 *
 * [OfflineState.markOffline] is passed `null`: a connectivity event knows nothing about when the
 * snapshot was taken, and null leaves whatever the last vaulted read recorded.
 *
 * Nothing is fetched here — marking offline must never itself start a request.
 *
 * iOS twin: not ported (tracked as an issue).
 */
internal class ConnectivityMonitor(
    context: Context,
    private val onOffline: () -> Unit = { OfflineState.markOffline(null) },
    private val scheduler: GraceScheduler = GraceScheduler { delayMs, action ->
        // A main-looper post: `registerDefaultNetworkCallback` with no handler delivers on
        // ConnectivityManager's own singleton callback thread, not one we own, so the wait goes
        // somewhere with a looper we know outlives it. At most one check is pending at a time, so
        // a Handler per wait costs nothing worth pooling for.
        val handler = Handler(Looper.getMainLooper())
        val task = Runnable { action() }
        val cancel: () -> Unit = { handler.removeCallbacks(task) }
        handler.postDelayed(task, delayMs)
        cancel
    },
    private val onInternet: (Boolean) -> Unit = { OfflineState.hasInternet = it },
) {
    private val manager = context.getSystemService(ConnectivityManager::class.java)
    private var callback: ConnectivityManager.NetworkCallback? = null

    /** The network we are waiting on, and the cancel handle for that wait. Touched from the
     *  callback thread and from whatever thread the scheduler fires on, hence the lock. */
    private val lock = Any()
    private var pending: Network? = null
    private var cancelPending: (() -> Unit)? = null

    /** Idempotent: a second start keeps the one registration. Owned by the view model —
     *  started when it is built, so a cold start is covered before the shell exists — and
     *  stopped when it is cleared. */
    fun start() {
        if (callback != null || manager == null) return
        val listener = object : ConnectivityManager.NetworkCallback() {
            override fun onLost(network: Network) {
                // The one event we can act on instantly: the default network is gone, full stop.
                clearGrace()
                onInternet(false)
                onOffline()
            }

            override fun onCapabilitiesChanged(network: Network, capabilities: NetworkCapabilities) {
                val validated = capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
                onInternet(validated)
                if (validated) {
                    clearGrace()
                } else {
                    graceFor(network)
                }
            }
        }
        if (runCatching { manager.registerDefaultNetworkCallback(listener) }.isSuccess) callback = listener
    }

    fun stop() {
        callback?.let { runCatching { manager?.unregisterNetworkCallback(it) } }
        callback = null
        // An unregistered monitor must not still mark the app offline seconds later.
        clearGrace()
    }

    private fun graceFor(network: Network) {
        synchronized(lock) {
            // Already waiting on this same network: do NOT restart the clock. An unvalidated
            // network keeps emitting capability updates (signal strength, metering), and a
            // restarted window would push the deadline out forever — the hotel Wi-Fi would never
            // be called offline at all, which is the case this class exists for.
            if (pending == network) return
            cancelPending?.invoke()
            pending = network
            cancelPending = scheduler.schedule(UNVALIDATED_GRACE_MS) { expire(network) }
        }
    }

    /** Fires only if [network] is still the one we were waiting on: validation, loss or a switch
     *  to another default network all clear the wait first. */
    private fun expire(network: Network) {
        synchronized(lock) {
            if (pending != network) return
            pending = null
            cancelPending = null
        }
        onOffline()
    }

    private fun clearGrace() {
        synchronized(lock) {
            cancelPending?.invoke()
            cancelPending = null
            pending = null
        }
    }

    companion object {
        /**
         * How long an unvalidated default network is given to finish validating before the app
         * calls itself offline. Long enough to cover a cellular hand-off and a Wi-Fi association
         * (both a second or two, occasionally more), short enough that a captive portal is caught
         * well before a read could have timed out against it ([OfflinePolicy.READ_DEADLINE_MS]).
         */
        const val UNVALIDATED_GRACE_MS = 8_000L
    }
}
