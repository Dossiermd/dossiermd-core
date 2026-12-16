package com.dossiermd

import com.dossiermd.ui.OfflineState
import org.robolectric.pluginapi.TestEnvironmentLifecyclePlugin

/**
 * Every Robolectric test starts online. [OfflineState] is a process-wide object and Robolectric runs every test in one
 * JVM, so a known-offline latch (or a frozen clock) left behind by an earlier test short-circuited the next test's first
 * reads: `ExerciseReplacementImportRetryTest` lost its "Import route" row inside a multi-class batch that way. Most
 * test classes run on a plain `android.app.Application`, so an app `onCreate` cannot reset it; this plugin runs before
 * every test's application is created. Registered in `META-INF/services`; pinned by [OfflineStateIsolationTest].
 */
class OfflineStateResetPlugin : TestEnvironmentLifecyclePlugin {
    override fun onSetupApplicationState() {
        OfflineState.nowMs = System::currentTimeMillis
        OfflineState.markOnline()
        // The same process-wide leak for "Update required" (ADR-0062): no test inherits it.
        com.dossiermd.data.ClientUpgradeState.clear()
    }
}
