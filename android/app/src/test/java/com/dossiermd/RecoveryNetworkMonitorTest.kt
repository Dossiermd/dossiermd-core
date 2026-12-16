package com.dossiermd

import android.app.Application
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import com.dossiermd.data.offline.RecoveryNetworkMonitor
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowNetwork

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = Application::class)
class RecoveryNetworkMonitorTest {
    @Test fun onlyOneForegroundCallbackIsRegisteredAndItIsRemovedOnStop() {
        val app = RuntimeEnvironment.getApplication()
        val manager = app.getSystemService(ConnectivityManager::class.java)
        val shadow = shadowOf(manager)
        var hints = 0
        val monitor = RecoveryNetworkMonitor(app) { hints++ }
        monitor.start()
        monitor.start()
        assertEquals(1, shadow.networkCallbacks.size)
        val listener = shadow.networkCallbacks.single()
        val network = ShadowNetwork.newInstance(1)
        listener.onAvailable(network)
        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        val validated = NetworkCapabilities()
        shadowOf(validated).addCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
        listener.onCapabilitiesChanged(network, validated)
        assertEquals(2, hints)
        monitor.stop()
        assertEquals(0, shadow.networkCallbacks.size)
    }

    private fun validated() = NetworkCapabilities().also {
        shadowOf(it).addCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
    }

    private fun listener(onHint: () -> Unit): ConnectivityManager.NetworkCallback {
        val app = RuntimeEnvironment.getApplication()
        RecoveryNetworkMonitor(app, onHint).start()
        return shadowOf(app.getSystemService(ConnectivityManager::class.java)).networkCallbacks.single()
    }

    /**
     * A validated network keeps emitting capability updates — signal
     * strength, metering, link bandwidth — and every one was a hint. Each hint wakes the recovery
     * loop, and that wake IS the end of its backoff wait, so on a network that could not reach
     * DossierMD the 2 → 30 s backoff collapsed into one attempt per capability update. The
     * sibling [com.dossiermd.data.offline.ConnectivityMonitor] already refuses to restart its clock
     * for the same `Network` for exactly this reason.
     */
    @Test fun repeatedCapabilityUpdatesForTheSameNetworkYieldOneHint() {
        var hints = 0
        val listener = listener { hints++ }
        val network = ShadowNetwork.newInstance(7)
        listener.onAvailable(network)
        repeat(5) { listener.onCapabilitiesChanged(network, validated()) }
        assertEquals("one network return is one hint, however many updates it emits", 1, hints)

        // No onAvailable first (the callback registered onto an existing network): still one.
        val other = ShadowNetwork.newInstance(8)
        repeat(3) { listener.onCapabilitiesChanged(other, validated()) }
        assertEquals("a different default network is a new hint", 2, hints)
    }

    /** The dedup keeps every hint that means something: a network that lost validation and got it
     *  back (a captive portal cleared, an upstream outage over) is a real return. */
    @Test fun aNetworkThatRevalidatesIsANewHint() {
        var hints = 0
        val listener = listener { hints++ }
        val network = ShadowNetwork.newInstance(9)
        listener.onCapabilitiesChanged(network, validated())
        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        listener.onCapabilitiesChanged(network, validated())
        listener.onCapabilitiesChanged(network, validated())
        assertEquals(2, hints)
    }
}
