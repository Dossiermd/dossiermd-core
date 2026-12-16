package com.dossiermd.ui

import android.os.Looper
import android.os.MessageQueue
import androidx.test.espresso.Espresso
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Compose's Robolectric idling strategy calls Espresso.onIdle on the main thread. Espresso 3.5.1
 * (what the unit tests resolved to transitively) posts that wait through the main looper as
 * ordinary messages; a layout's sync barrier, whose frame is due later on Robolectric's paused
 * clock, then stranded the last one and DecimalInsuranceFormsTest parked forever (CI, 2026-11-13).
 * Espresso 3.6+ waits in place on the main thread. A real barrier here makes that deterministic:
 * the old path cannot finish, and the watchdog turns the hang into a failure.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class EspressoMainThreadIdleTest {
    @Test fun onIdleOnTheMainThreadIsNotStrandedBehindASyncBarrier() {
        val queue = Looper.getMainLooper().queue
        val token = MessageQueue::class.java.getDeclaredMethod("postSyncBarrier")
            .apply { isAccessible = true }.invoke(queue) as Int
        val main = Thread.currentThread()
        val watchdog = Thread {
            try { Thread.sleep(30_000); main.interrupt() } catch (_: InterruptedException) {}
        }.apply { isDaemon = true; start() }
        try {
            assertEquals(42, Espresso.onIdle { 42 })
        } finally {
            watchdog.interrupt(); watchdog.join(); Thread.interrupted()
            MessageQueue::class.java.getDeclaredMethod("removeSyncBarrier", Int::class.javaPrimitiveType)
                .apply { isAccessible = true }.invoke(queue, token)
        }
    }
}
