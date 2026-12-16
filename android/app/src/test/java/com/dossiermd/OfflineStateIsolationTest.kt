package com.dossiermd

import com.dossiermd.ui.OfflineState
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.FixMethodOrder
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.MethodSorters
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * A test that ends known-offline must not leak that into the next one ([OfflineStateResetPlugin]). The first method
 * deliberately leaves the latch set and the dwell clock frozen; the second, run after it in the same JVM, must start
 * online on the real clock.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@FixMethodOrder(MethodSorters.NAME_ASCENDING)
class OfflineStateIsolationTest {
    @Test fun a_aTestCanEndKnownOfflineWithAFrozenClock() {
        OfflineState.nowMs = { 0L }
        OfflineState.markOffline(null)
        assertTrue(OfflineState.shortCircuit)
    }

    @Test fun b_theNextTestStartsOnlineOnTheRealClock() {
        assertFalse(OfflineState.shortCircuit)
        assertTrue(kotlin.math.abs(System.currentTimeMillis() - OfflineState.nowMs()) < 60_000)
    }
}
