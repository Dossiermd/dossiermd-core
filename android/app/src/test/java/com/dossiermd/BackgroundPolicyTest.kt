package com.dossiermd

import com.dossiermd.data.BackgroundJob
import com.dossiermd.data.BackgroundLevel
import com.dossiermd.data.LARGE_TRANSFER_BYTES
import com.dossiermd.data.allowBackgroundRun
import com.dossiermd.data.intervalMinutesFor
import com.dossiermd.data.parseBackgroundLevel
import com.dossiermd.data.shouldConfirmLargeTransfer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Pins the "Data & background settings" policy: the background-level preference parse, the
 * per-job cadence table, and the Wi-Fi-only/metered gating for periodic sync and large
 * transfers. iOS twin: `ios/DossierMDTests/BackgroundPolicyTests.swift` covers the shared
 * surface only (the cadence table is Android-only).
 */
class BackgroundPolicyTest {

    // --- parseBackgroundLevel ---------------------------------------------------------------

    @Test
    fun `parses the three valid levels`() {
        assertEquals(BackgroundLevel.LOW, parseBackgroundLevel("low"))
        assertEquals(BackgroundLevel.BALANCED, parseBackgroundLevel("balanced"))
        assertEquals(BackgroundLevel.HIGH, parseBackgroundLevel("high"))
    }

    @Test
    fun `anything unrecognised defaults to balanced`() {
        for (raw in listOf(null, "", "HIGH", "medium")) {
            assertEquals("raw=$raw", BackgroundLevel.BALANCED, parseBackgroundLevel(raw))
        }
    }

    // --- interval table ------------------------------------------------------------------------

    @Test
    fun `interval table is pinned exactly`() {
        assertEquals(360L, intervalMinutesFor(BackgroundJob.REMINDER_POLL, BackgroundLevel.LOW))
        assertEquals(180L, intervalMinutesFor(BackgroundJob.REMINDER_POLL, BackgroundLevel.BALANCED))
        assertEquals(60L, intervalMinutesFor(BackgroundJob.REMINDER_POLL, BackgroundLevel.HIGH))

        assertEquals(720L, intervalMinutesFor(BackgroundJob.HEALTH_SYNC, BackgroundLevel.LOW))
        assertEquals(360L, intervalMinutesFor(BackgroundJob.HEALTH_SYNC, BackgroundLevel.BALANCED))
        assertEquals(180L, intervalMinutesFor(BackgroundJob.HEALTH_SYNC, BackgroundLevel.HIGH))

        assertEquals(30L, intervalMinutesFor(BackgroundJob.CGM_SYNC, BackgroundLevel.LOW))
        assertEquals(15L, intervalMinutesFor(BackgroundJob.CGM_SYNC, BackgroundLevel.BALANCED))
        assertEquals(15L, intervalMinutesFor(BackgroundJob.CGM_SYNC, BackgroundLevel.HIGH))

        assertEquals(720L, intervalMinutesFor(BackgroundJob.SCREEN_TIME_SYNC, BackgroundLevel.LOW))
        assertEquals(360L, intervalMinutesFor(BackgroundJob.SCREEN_TIME_SYNC, BackgroundLevel.BALANCED))
        assertEquals(360L, intervalMinutesFor(BackgroundJob.SCREEN_TIME_SYNC, BackgroundLevel.HIGH))
    }

    @Test
    fun `every cell is at or above WorkManager's 15-minute periodic floor`() {
        for (job in BackgroundJob.values()) {
            for (level in BackgroundLevel.values()) {
                assertTrue("$job/$level", intervalMinutesFor(job, level) >= 15L)
            }
        }
    }

    // --- allowBackgroundRun ---------------------------------------------------------------------

    @Test
    fun `allowBackgroundRun truth table`() {
        assertTrue(allowBackgroundRun(wifiOnly = false, isMetered = false))
        assertTrue(allowBackgroundRun(wifiOnly = false, isMetered = true))
        assertTrue(allowBackgroundRun(wifiOnly = true, isMetered = false))
        assertFalse(allowBackgroundRun(wifiOnly = true, isMetered = true))
    }

    // --- large-transfer confirmation ------------------------------------------------------------

    @Test
    fun `LARGE_TRANSFER_BYTES is 5 MiB`() {
        assertEquals(5_242_880L, LARGE_TRANSFER_BYTES)
    }

    @Test
    fun `size boundary is exact`() {
        assertFalse(shouldConfirmLargeTransfer(5_242_879L, wifiOnly = true, isMetered = true))
        assertTrue(shouldConfirmLargeTransfer(5_242_880L, wifiOnly = true, isMetered = true))
    }

    @Test
    fun `an unknown size counts as large`() {
        assertTrue(shouldConfirmLargeTransfer(null, wifiOnly = true, isMetered = true))
        assertFalse(shouldConfirmLargeTransfer(null, wifiOnly = false, isMetered = true))
    }

    @Test
    fun `a huge transfer is unconfirmed unless both conditions hold`() {
        val huge = 500L * 1024 * 1024
        assertFalse(shouldConfirmLargeTransfer(huge, wifiOnly = false, isMetered = true))
        assertFalse(shouldConfirmLargeTransfer(huge, wifiOnly = true, isMetered = false))
    }
}
