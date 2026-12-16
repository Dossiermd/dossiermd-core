package com.dossiermd

import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.OfflineState
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Hysteresis on the global offline flag.
 *
 * On a slow link one heavy read ran out its vault attempt and flipped the whole app offline;
 * recovery's three small reads answered a second later and flipped it back; `recoveryVersion`
 * re-ran every mounted read, the heavy one stalled again — a ~12 s cycle, indefinitely.
 *
 * The rule pinned here: ENTERING offline stays immediate (`OfflineFallbackDeadlineTest` pins the
 * stalled-read half), automatic evidence may only LEAVE after a dwell that doubles on a flap, and a
 * retry the user asked for that is answered leaves at once. Pure — [OfflineState.nowMs] is the clock.
 */
class OfflineStateHysteresisTest {
    private var now = 1_000_000L

    @Before fun setUp() {
        OfflineState.nowMs = { now }
        OfflineState.markOnline()
    }

    @After fun tearDown() {
        OfflineState.markOnline()
        OfflineState.nowMs = System::currentTimeMillis
    }

    /** One offline episode that is left the moment the current dwell allows; returns its dwell. */
    private fun flap(gapBeforeMs: Long): Long {
        now += gapBeforeMs
        OfflineState.markOffline(null)
        val dwell = OfflineState.dwellRemainingMs()
        now += dwell
        assertTrue(OfflineState.markReachable())
        return dwell
    }

    @Test fun oneStalledReadStillFlipsTheAppAtOnce() {
        OfflineState.markOffline(1_234L)
        assertTrue("entering offline is never damped", OfflineState.offline)
        assertTrue(OfflineState.shortCircuit)
    }

    @Test fun anAutomaticAnswerCannotEndOfflineBeforeTheMinimumDwell() {
        OfflineState.markOffline(1_234L)
        val version = OfflineState.recoveryVersion

        now += OfflineState.MIN_DWELL_MS - 1
        assertFalse("inside the dwell", OfflineState.markReachable())
        assertTrue(OfflineState.offline)
        assertEquals("a refused exit sweeps nothing", version, OfflineState.recoveryVersion)
        assertEquals("and keeps the dated snapshot", 1_234L, OfflineState.snapshotAt)

        now += 1
        assertTrue(OfflineState.markReachable())
        assertFalse(OfflineState.offline)
        assertEquals("exactly one sweep for the episode", version + 1, OfflineState.recoveryVersion)
    }

    @Test fun aFlipCannotRepeatFasterThanTheMinimumDwell() {
        assertEquals(OfflineState.MIN_DWELL_MS, flap(gapBeforeMs = 0))
        // Back offline 12 s later — the heavy read stalling again once the sweep re-ran it.
        now += OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS
        OfflineState.markOffline(null)
        now += OfflineState.MIN_DWELL_MS
        assertFalse("a flap doubles the dwell", OfflineState.markReachable())
        now += OfflineState.MIN_DWELL_MS
        assertTrue(OfflineState.markReachable())
    }

    @Test fun aFlappingLinkDoublesTheDwellUpToTheCap() {
        val gap = OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS
        val dwells = listOf(flap(0)) + List(6) { flap(gap) }
        assertEquals(listOf(2_000L, 4_000L, 8_000L, 16_000L, 30_000L, 30_000L, 30_000L), dwells)
        assertEquals(OfflinePolicy.RECOVERY_RETRY_MAX_MS, OfflineState.MAX_DWELL_MS)
    }

    @Test fun aQuietSpellStartsTheNextEpisodeFromTheMinimum() {
        flap(0)
        flap(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS)
        assertEquals(OfflineState.MIN_DWELL_MS, flap(OfflineState.FLAP_WINDOW_MS))
    }

    @Test fun reMarkingOfflineWhileOfflineDoesNotPushTheExitBack() {
        // Every vault-served read re-marks offline; if that restarted the dwell, a screen that kept
        // reading from the snapshot could hold the app offline for ever.
        OfflineState.markOffline(1_234L)
        now += OfflineState.MIN_DWELL_MS - 1
        OfflineState.markOffline(1_234L)
        now += 1
        assertTrue(OfflineState.markReachable())
    }

    @Test fun anAnsweredUserRetryEndsOfflineAtOnce() {
        OfflineState.markOffline(1_234L)
        val version = OfflineState.recoveryVersion
        OfflineState.retry()
        assertEquals("the user's retry lifts the dwell", 0L, OfflineState.dwellRemainingMs())
        assertTrue(OfflineState.markReachable())
        assertFalse(OfflineState.offline)
        assertFalse(OfflineState.retryArmed)
        assertEquals(version + 1, OfflineState.recoveryVersion)
    }

    @Test fun anAnswerWhileOnlineChangesNothing() {
        val version = OfflineState.recoveryVersion
        assertTrue(OfflineState.markReachable())
        assertEquals(0L, OfflineState.dwellRemainingMs())
        assertEquals(version, OfflineState.recoveryVersion)
    }

    @Test fun anAuthoritativeReturnOnlineForgetsTheFlapHistory() {
        flap(0)
        flap(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS)
        // A sign-in, an unlock or a sign-out is a fresh start, not the next lap of the same link.
        OfflineState.markOnline()
        assertEquals(OfflineState.MIN_DWELL_MS, flap(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS))
    }

    /**
     * The dwell is measured on the wall clock, which NTP, NITZ or the user can step. A clock stepped
     * back an hour used to hold the app offline for that hour of real time. [dwellRemainingMs]'s
     * clamp only capped the value reported at any one moment, so recovery's hold loop waited 2 s,
     * saw 2 s again and repeated until the wall clock caught up.
     */
    @Test fun aClockSteppedBackwardsCannotHoldOfflineLongerThanTheDwell() {
        OfflineState.markOffline(null)
        now -= 3_600_000L
        assertTrue(OfflineState.dwellRemainingMs() <= OfflineState.MIN_DWELL_MS)
        now += OfflineState.MIN_DWELL_MS
        assertEquals(0L, OfflineState.dwellRemainingMs())
        assertTrue("an hour of clock skew held the app offline", OfflineState.markReachable())
    }

    /** A clock stepped back must not double the next dwell by making the last exit look recent. */
    @Test fun aClockSteppedBackwardsIsNotAFlap() {
        flap(0)
        now -= 3_600_000L
        OfflineState.markOffline(null)
        assertEquals(OfflineState.MIN_DWELL_MS, OfflineState.dwellRemainingMs())
    }

    /**
     * The same step must not leave a user's retry armed for the hour either: an armed retry lifts
     * the known-offline short-circuit, so every read would pay a network attempt again.
     */
    @Test fun aClockSteppedBackwardsExpiresAnArmedRetry() {
        OfflineState.markOffline(null)
        OfflineState.retry()
        now -= 3_600_000L
        assertFalse("a retry cannot outlive its own deadline because the clock moved", OfflineState.retryArmed)
        assertTrue(OfflineState.shortCircuit)
    }
}
