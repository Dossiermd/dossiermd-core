package com.dossiermd.data.offline

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities

/** A network return is a hint to retry the API, never proof that the server is reachable.
 * The foreground retry loop also covers server recovery on an unchanged network.
 *
 * One hint per network per validation. A validated network keeps emitting capability
 * updates — signal strength, metering, link bandwidth — and each hint wakes the recovery loop,
 * whose wake IS the end of its backoff wait: hinting on every update collapsed the 2 → 30 s
 * backoff into one attempt per update against a server that was not answering. [ConnectivityMonitor]
 * refuses to restart its clock for the same `Network` for the same reason.
 *
 * Twin: iOS `Data/NetworkStatus.swift` (`PathHintGate`) — keyed on (satisfied, interface names),
 * since NWPath exposes no network identity. */
internal class RecoveryNetworkMonitor(context: Context, private val onAvailable: () -> Unit) {
    private val manager = context.getSystemService(ConnectivityManager::class.java)
    private var callback: ConnectivityManager.NetworkCallback? = null

    fun start() {
        if (callback != null || manager == null) return
        val listener = object : ConnectivityManager.NetworkCallback() {
            /** The network already hinted in its current validation state. One registration's
             *  callbacks arrive serially on ConnectivityManager's callback thread, so no lock. */
            private var hinted: Network? = null

            override fun onAvailable(network: Network) = hint(network)

            override fun onCapabilitiesChanged(network: Network, capabilities: NetworkCapabilities) {
                if (capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)) {
                    hint(network)
                } else if (hinted == network) {
                    // Validation lost: getting it back (a captive portal cleared, an upstream
                    // outage over) is a genuine return, so it hints again.
                    hinted = null
                }
            }

            private fun hint(network: Network) {
                if (hinted == network) return
                hinted = network
                this@RecoveryNetworkMonitor.onAvailable()
            }
        }
        if (runCatching { manager.registerDefaultNetworkCallback(listener) }.isSuccess) callback = listener
    }

    fun stop() {
        callback?.let { runCatching { manager?.unregisterNetworkCallback(it) } }
        callback = null
    }
}
