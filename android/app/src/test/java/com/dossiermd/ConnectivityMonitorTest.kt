package com.dossiermd

import android.app.Application
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import com.dossiermd.data.offline.ConnectivityMonitor
import com.dossiermd.data.offline.GraceScheduler
import com.dossiermd.data.offline.hasValidatedNetwork
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowNetwork

/**
 * The grace window on an unvalidated default network.
 *
 * `registerDefaultNetworkCallback` delivers `onAvailable` and the first `onCapabilitiesChanged`
 * BEFORE validation completes, so "not validated" is the normal state of a network that has just
 * appeared. Marking the app offline there showed "Offline · saved …" and the vault snapshot to a
 * user with four bars for up to 30 s after every hand-off — nothing re-reads the network, and
 * `markOnline` comes only from the recovery job's backoff. The asymmetry of the class is kept:
 * nothing here ever marks the app back online.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = Application::class)
class ConnectivityMonitorTest {
    /** A hand-wound scheduler: the grace window is driven by the test, never by a real wait. */
    private class ManualScheduler : GraceScheduler {
        val delays = mutableListOf<Long>()
        var cancels = 0
        var pending: (() -> Unit)? = null

        override fun schedule(delayMs: Long, action: () -> Unit): () -> Unit {
            delays += delayMs
            pending = action
            return {
                cancels++
                // Only the wait we handed this lambda out for; a superseding schedule has already
                // replaced `pending` by the time a stale cancel could arrive.
                if (pending === action) pending = null
            }
        }

        /** Runs the pending check, as the looper would when the window elapses. */
        fun elapse() {
            val action = pending
            pending = null
            action?.invoke()
        }
    }

    private fun validated(): NetworkCapabilities {
        val caps = NetworkCapabilities()
        shadowOf(caps).addCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
        return caps
    }

    private class Fixture {
        val app: Application = RuntimeEnvironment.getApplication()
        val shadow = shadowOf(app.getSystemService(ConnectivityManager::class.java))
        val scheduler = ManualScheduler()
        var offlines = 0
        var internet: Boolean? = null
        val monitor = ConnectivityMonitor(app, { offlines++ }, scheduler) { internet = it }

        fun listener(): ConnectivityManager.NetworkCallback {
            monitor.start()
            return shadow.networkCallbacks.single()
        }
    }

    @Test fun anUnvalidatedNetworkIsGivenTheGraceWindowInsteadOfAnImmediateOffline() {
        val f = Fixture()
        val listener = f.listener()
        val network = ShadowNetwork.newInstance(1)

        listener.onAvailable(network)
        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        assertEquals("a network that has only just appeared must not mark the app offline", 0, f.offlines)
        assertEquals(listOf(ConnectivityMonitor.UNVALIDATED_GRACE_MS), f.scheduler.delays)

        // Signal-strength and metering changes keep the callbacks coming on a network that never
        // validates; if each one restarted the clock the hotel Wi-Fi would never be called offline.
        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        assertEquals("the window must not be restarted by a repeat update", 1, f.scheduler.delays.size)

        f.scheduler.elapse()
        assertEquals("still unvalidated when the window elapsed: offline", 1, f.offlines)
    }

    @Test fun validatingInsideTheGraceWindowNeverMarksTheAppOffline() {
        val f = Fixture()
        val listener = f.listener()
        val network = ShadowNetwork.newInstance(2)

        listener.onAvailable(network)
        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        listener.onCapabilitiesChanged(network, validated())
        assertEquals("validation must cancel the pending check", 1, f.scheduler.cancels)
        assertNull(f.scheduler.pending)

        f.scheduler.elapse()
        assertEquals("a validated hand-off must never show the vault snapshot", 0, f.offlines)
    }

    /** The banner blames the server only while the phone itself is on the internet. */
    @Test fun workingInternetIsKnownFromValidationAndEndsWithTheNetwork() {
        val f = Fixture()
        val listener = f.listener()
        val network = ShadowNetwork.newInstance(9)

        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        assertEquals(false, f.internet)
        listener.onCapabilitiesChanged(network, validated())
        assertEquals(true, f.internet)
        listener.onLost(network)
        assertEquals(false, f.internet)
    }

    @Test fun aLostNetworkMarksOfflineImmediatelyAndDropsThePendingCheck() {
        val f = Fixture()
        val listener = f.listener()
        val network = ShadowNetwork.newInstance(3)

        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        listener.onLost(network)
        assertEquals("a lost network is acted on the instant it happens", 1, f.offlines)

        f.scheduler.elapse()
        assertEquals("the cancelled check must not mark offline a second time", 1, f.offlines)
    }

    @Test fun aNewDefaultNetworkSupersedesTheCheckPendingOnTheOldOne() {
        val f = Fixture()
        val listener = f.listener()
        val old = ShadowNetwork.newInstance(4)
        val new = ShadowNetwork.newInstance(5)

        listener.onCapabilitiesChanged(old, NetworkCapabilities())
        listener.onAvailable(new)
        listener.onCapabilitiesChanged(new, NetworkCapabilities())
        assertEquals("the old network's wait must be cancelled, not left to fire", 1, f.scheduler.cancels)
        assertEquals("the new network gets its own window", 2, f.scheduler.delays.size)

        f.scheduler.elapse()
        assertEquals("one offline, for the network we are actually on", 1, f.offlines)
    }

    @Test fun stopCancelsAPendingCheck() {
        val f = Fixture()
        val listener = f.listener()
        val network = ShadowNetwork.newInstance(6)

        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        f.monitor.stop()
        assertEquals(0, f.shadow.networkCallbacks.size)

        f.scheduler.elapse()
        assertEquals("an unregistered monitor must not mark the app offline later", 0, f.offlines)
    }

    // --- the cold start's pre-check -----------------------------------------------------

    private fun manager(): ConnectivityManager =
        RuntimeEnvironment.getApplication().getSystemService(ConnectivityManager::class.java)

    @Test fun noActiveNetworkIsNoValidatedNetwork() {
        shadowOf(manager()).setActiveNetworkInfo(null)
        assertFalse(hasValidatedNetwork(RuntimeEnvironment.getApplication()))
    }

    @Test fun anActiveNetworkThePlatformHasNotValidatedIsNoValidatedNetwork() {
        val manager = manager()
        shadowOf(manager).setNetworkCapabilities(manager.activeNetwork, NetworkCapabilities())
        assertFalse(hasValidatedNetwork(RuntimeEnvironment.getApplication()))
    }

    @Test fun aValidatedActiveNetworkIsOne() {
        val manager = manager()
        shadowOf(manager).setNetworkCapabilities(manager.activeNetwork, validated())
        assertTrue(hasValidatedNetwork(RuntimeEnvironment.getApplication()))
    }
}
