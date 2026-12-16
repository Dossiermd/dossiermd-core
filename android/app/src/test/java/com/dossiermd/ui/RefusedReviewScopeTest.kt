package com.dossiermd.ui

import com.dossiermd.data.offline.OfflineQueue
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Regression: a refused entry's review state must not leak onto another day (data loss on save)
 *  and a fresh dialog open must still supersede a same-day refusal (no duplicate). */
class RefusedReviewScopeTest {
    private fun cycle(key: String, day: String, failure: Int? = 422) = OfflineQueue.PendingWrite(
        key, "cycle_log", "fam", "cycle", """{"member_id":"m","logged_on":"$day","symptoms":[]}""", 1L, failureStatus = failure)
    private fun intimacy(key: String, day: String) = OfflineQueue.PendingWrite(
        key, "intimacy", "fam", "intimacy", """{"member_id":"m","logged_on":"$day","sexual_activity":"protected"}""", 1L, failureStatus = 422)

    @Test fun reviewKeyOnlyAppliesToItsOwnDay() {
        val pending = listOf(cycle("k1", "2026-10-03"))
        assertEquals("k1", reviewDayFor(pending, "k1", "2026-10-03")?.idempotencyKey)
        assertNull(reviewDayFor(pending, "k1", "2026-10-05"))
        assertNull(reviewDayFor(pending, null, "2026-10-03"))
        assertNull(reviewDayFor(listOf(cycle("k1", "2026-10-03", failure = null)), "k1", "2026-10-03"))
    }

    @Test fun freshIntimacyOpenSupersedesSameDayRefusalOnly() {
        val refusals = listOf(intimacy("a", "2026-10-03"))
        assertEquals("a", refusalToSupersede(refusals, null, "2026-10-03")?.idempotencyKey)
        assertNull(refusalToSupersede(refusals, null, "2026-10-05"))
        assertEquals("a", refusalToSupersede(refusals, "a", "2026-10-05")?.idempotencyKey)
    }

    @Test fun corruptRefusalBodyIsSkippedNotThrown() {
        val corrupt = OfflineQueue.PendingWrite("bad", "intimacy", "fam", "intimacy", "{not json", 1L, failureStatus = 422)
        val refusals = listOf(corrupt, intimacy("a", "2026-10-03"))
        assertEquals("a", refusalToSupersede(refusals, null, "2026-10-03")?.idempotencyKey)
        assertNull(refusalToSupersede(listOf(corrupt), null, "2026-10-03"))
    }
}
