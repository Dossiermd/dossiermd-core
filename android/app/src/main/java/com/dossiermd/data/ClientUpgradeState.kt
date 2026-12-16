package com.dossiermd.data

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/**
 * App-wide "Update required" state (ADR-0062), the [com.dossiermd.ui.OfflineState] singleton
 * pattern: Compose snapshot state, safe to write from OkHttp/IO threads. MEMORY ONLY, never
 * persisted, so a process restart asks the server again. Setting it ends no session and clears
 * nothing; the root shows [com.dossiermd.ui.UpdateRequiredScreen] over everything while it is set.
 *
 * Raised by [ClientSignalInterceptor] (DossierMD's 426 `client_upgrade_required`), the start
 * check ([DossierMDRepository.checkClientPolicy]) and an unknown `tno_mode`. Cleared only by a
 * "Check again" that finds this build at or above the floor.
 */
object ClientUpgradeState {
    var required by mutableStateOf(false)
        private set

    /**
     * The person chose "View offline copy" on the Update required screen.
     * Memory only, like [required]. While it is set the root shows the normal app
     * (the app lock first, as always) reading the offline vault, and [ClientSignalInterceptor]
     * lets NO request leave except the public `/client-policy` re-check. It unlocks nothing and
     * ends nothing: it only stops hiding data this device already holds.
     */
    var viewingOffline by mutableStateOf(false)
        private set

    fun raise() { required = true }
    fun viewOffline() { if (required) viewingOffline = true }
    fun leaveOffline() { viewingOffline = false }
    fun clear() { required = false; viewingOffline = false }
}
