package com.dossiermd

import com.dossiermd.notify.nextWakeDelayMs
import com.dossiermd.notify.parseDueAt
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.time.Instant

/**
 * Pins the one-shot reminder wake (notify/ReminderWake.kt): after each poll the worker asks the
 * server for the next timed reminder (`GET …/notifications/next-due`) and arms a poll just after
 * it, so a 21:00 medication reminder surfaces at 21:00 instead of at the next 3-hourly tick. The
 * WorkManager wiring is device-only; the decision of whether and when to arm is pinned here.
 */
class ReminderWakeTest {

    private val now = Instant.parse("2026-09-26T12:00:00Z")

    @Test
    fun `nothing due arms nothing`() {
        assertNull(nextWakeDelayMs(null, now))
    }

    @Test
    fun `a due time long past arms nothing`() {
        assertNull(nextWakeDelayMs(now.minusSeconds(5 * 60 + 1), now))
        assertNull(nextWakeDelayMs(now.minusSeconds(3 * 3600), now))
    }

    @Test
    fun `a due time just past by this clock is looked for again shortly`() {
        for (behind in listOf(0L, 20L, 5 * 60L)) {
            assertEquals(30_000L, nextWakeDelayMs(now.minusSeconds(behind), now))
        }
    }

    @Test
    fun `ten minutes ahead wakes thirty seconds after it`() {
        assertEquals(10 * 60_000L + 30_000L, nextWakeDelayMs(now.plusSeconds(10 * 60), now))
    }

    @Test
    fun `further ahead than a day is left to the periodic poll`() {
        assertNull(nextWakeDelayMs(now.plusSeconds(30 * 3600), now))
    }

    @Test
    fun `exactly a day ahead is still armed`() {
        assertEquals(24 * 3_600_000L + 30_000L, nextWakeDelayMs(now.plusSeconds(24 * 3600), now))
    }

    @Test
    fun `due_at parses a Z instant, an offset and a naive UTC stamp`() {
        assertEquals(Instant.parse("2026-09-26T20:00:00Z"), parseDueAt("2026-09-26T20:00:00Z"))
        assertEquals(Instant.parse("2026-09-26T20:00:00Z"), parseDueAt("2026-09-26T20:00:00+00:00"))
        assertEquals(Instant.parse("2026-09-26T18:00:00Z"), parseDueAt("2026-09-26T20:00:00+02:00"))
        assertEquals(Instant.parse("2026-09-26T20:00:00Z"), parseDueAt("2026-09-26T20:00:00"))
    }

    @Test
    fun `a missing or unreadable due_at is null`() {
        assertNull(parseDueAt(null))
        assertNull(parseDueAt(""))
        assertNull(parseDueAt("tomorrow"))
    }
}
