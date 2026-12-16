package com.dossiermd

import com.dossiermd.ui.MAX_CYCLE_NUMBER
import com.dossiermd.ui.OPEN_ENDED_CYCLES
import com.dossiermd.ui.courseProgress
import com.dossiermd.ui.cycleSchedule
import com.dossiermd.ui.cycleStartDate
import com.dossiermd.ui.cycleStatus
import com.dossiermd.ui.nextInfusion
import com.dossiermd.ui.relativeDay
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Treatment-cycle twin parity — the Kotlin half of `web/src/lib/treatment.test.ts`.
 *
 * These pin the SAME worked examples as the web tests and as the backend's
 * `tests/test_treatment.py`, so a drift on any one platform fails here. The example is the
 * 2026-08-25 audit's exact reproduction: 116 days into 14-day cycles, 12 planned, which the
 * old clients answered with an infusion date four months in the PAST.
 */
class TreatmentTwinTest {

    private val startedOn = "2026-05-01"
    private val today = "2026-08-25" // 116 days in

    @Test
    fun `nextInfusion returns the next cycle, never the first`() {
        val next = nextInfusion(startedOn, 14, 12, today)!!
        // 116 days in = C9D5, so cycle 10 starts at day 9*14 = 126.
        assertEquals("2026-09-04", next.on)
        assertEquals(10, next.cycle)
        assertTrue("a reminder in the past renders as OVERDUE", next.on >= today)
    }

    @Test
    fun `nextInfusion counts today when today is an infusion day`() {
        // Day 1 of cycle 9 = 2026-05-01 + 8*14 = 2026-08-21.
        val next = nextInfusion(startedOn, 14, 12, "2026-08-21")!!
        assertEquals("2026-08-21", next.on)
        assertEquals(9, next.cycle)
    }

    @Test
    fun `nextInfusion keeps a future regimen on its real first day`() {
        assertEquals(startedOn, nextInfusion(startedOn, 14, 12, "2026-04-01")!!.on)
    }

    @Test
    fun `nextInfusion reports what is left of the planned course`() {
        val next = nextInfusion(startedOn, 14, 12, today)!!
        assertEquals(3, next.remaining) // cycles 10, 11, 12
        assertEquals(cycleStartDate(startedOn, 14, 12), next.until)
    }

    @Test
    fun `nextInfusion is null once the planned course is finished`() {
        assertNull(nextInfusion(startedOn, 14, 12, "2027-06-01"))
    }

    @Test
    fun `nextInfusion leaves an open-ended regimen open-ended`() {
        val next = nextInfusion(startedOn, 14, null, today)!!
        assertNull(next.remaining)
        assertNull(next.until)
    }

    @Test
    fun `cycleSchedule lists every planned cycle with its first and last day`() {
        val rows = cycleSchedule("2026-01-01", 14, 4, "2026-01-20")
        assertEquals(4, rows.size)
        assertEquals("2026-01-01", rows[0].firstDay)
        assertEquals("2026-01-14", rows[0].lastDay)
        assertEquals("2026-01-15", rows[1].firstDay)
        assertEquals("2026-01-28", rows[1].lastDay)
    }

    @Test
    fun `cycleSchedule marks where the person is now`() {
        val rows = cycleSchedule("2026-01-01", 14, 4, "2026-01-20")
        assertEquals(listOf("done", "current", "upcoming", "upcoming"), rows.map { it.state })
    }

    @Test
    fun `cycleSchedule caps an open-ended regimen`() {
        assertEquals(OPEN_ENDED_CYCLES, cycleSchedule("2026-01-01", 7, null, "2026-01-20").size)
    }

    @Test
    fun `cycleStatus clamps an absurd start date`() {
        // The audit stored started_on=0001-01-01 through the API before it was bounded.
        val s = cycleStatus("0001-01-01", 1, null, "2026-08-25")
        assertTrue(s.cycle <= MAX_CYCLE_NUMBER)
        assertTrue("C739853D1 broke the row layout", s.label.length < 12)
    }

    @Test
    fun `cycleStatus survives a zero cycle length`() {
        val s = cycleStatus("2026-01-01", 0, null, "2026-08-25")
        assertTrue(s.cycle >= 1)
    }

    @Test
    fun `courseProgress reports the fraction complete`() {
        assertEquals(0f, courseProgress("2026-01-01", 14, 4, "2026-01-01")!!, 0.01f)
        assertEquals(1f, courseProgress("2026-01-01", 14, 4, "2026-02-26")!!, 0.05f)
    }

    @Test
    fun `courseProgress is null for an open-ended regimen`() {
        assertNull(courseProgress("2026-01-01", 14, null, "2026-02-01"))
    }

    @Test
    fun `relativeDay speaks the way a patient thinks`() {
        assertEquals("today", relativeDay("2026-08-25", "2026-08-25"))
        assertEquals("tomorrow", relativeDay("2026-08-26", "2026-08-25"))
        assertEquals("in 10 days", relativeDay("2026-09-04", "2026-08-25"))
    }
}
