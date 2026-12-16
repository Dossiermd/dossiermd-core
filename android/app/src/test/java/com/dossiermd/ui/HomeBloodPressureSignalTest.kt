package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import org.junit.Assert.*
import org.junit.Test

/**
 * Pins the BP signal examples in web/src/lib/signals.test.ts: a signal speaks in the person's own range
 * terms (never "normal" or a hypertension stage), only with a COMPLETE paired personal range, plus the
 * one fixed-limit urgency prompt.
 */
class HomeBloodPressureSignalTest {
    private val mine = DrawableBand(low = 100.0, high = 130.0, value2Low = 60.0, value2High = 85.0)
    private fun reading(sys: Double, dia: Double?, date: String = "2026-09-07") =
        canonicalReadingFixture(MeasurementOut("bp-$date", "person", "blood_pressure", "mmHg", "${date}T08:00:00Z", sys, dia))
    private fun readings(sys: Double, dia: Double) = listOf(
        reading(115.0, 70.0, "2026-09-05"), reading(118.0, 75.0, "2026-09-06"), reading(sys, dia),
    )
    // Two hours after the fixture's newest reading (2026-09-07T08:00Z): fresh for the urgent prompt.
    private val nowMs = java.time.Instant.parse("2026-09-07T10:00:00Z").toEpochMilli()
    private fun signal(sys: Double, dia: Double, range: DrawableBand? = mine) = homeBloodPressureSignal(readings(sys, dia), range, nowMs)

    @Test fun `a signal is worded in the persons own range terms`() {
        val within = signal(120.0, 75.0)!!
        assertEquals("Latest blood pressure reading is within your range", within.headline)
        assertFalse(within.elevated)
        assertEquals("3 readings · latest 120/75", within.evidence)
        assertEquals(listOf(115.0, 118.0, 120.0), within.points)
        assertEquals("Latest blood pressure reading is above your range", signal(135.0, 70.0)!!.headline)
        // Either value outside is outside; high wins a split.
        assertEquals("Latest blood pressure reading is above your range", signal(120.0, 90.0)!!.headline)
        assertEquals("Latest blood pressure reading is above your range", signal(95.0, 90.0)!!.headline)
        assertEquals("Latest blood pressure reading is below your range", signal(95.0, 70.0)!!.headline)
        assertTrue(signal(135.0, 70.0)!!.elevated)
        // Never a stage, a category or "normal".
        listOf(signal(135.0, 70.0)!!, within, signal(95.0, 70.0)!!).forEach {
            assertFalse(it.headline.contains("normal", ignoreCase = true))
            assertFalse(it.headline.contains("stage", ignoreCase = true))
            assertFalse(it.headline.contains("hypertens", ignoreCase = true))
        }
    }

    @Test fun `no signal without a complete paired personal range`() {
        assertNull(signal(135.0, 85.0, range = null))
        assertNull(signal(135.0, 85.0, range = DrawableBand(low = 100.0, high = 130.0)))
        assertNull(signal(135.0, 85.0, range = DrawableBand(high = 130.0, value2High = 85.0)))
        assertNull(signal(135.0, 85.0, range = DrawableBand(value2Low = 60.0, value2High = 85.0)))
    }

    @Test fun `a latest reading of 180 over 120 or above says to get help whether or not a range is set`() {
        val urgent = "Very high reading (180/120 or above). If you feel unwell, get medical help."
        listOf(185.0 to 70.0, 100.0 to 125.0).forEach { (s, d) ->
            listOf(null, mine).forEach { range ->
                val sig = signal(s, d, range)!!
                assertEquals(urgent, sig.headline)
                assertTrue(sig.elevated)
                assertTrue(sig.urgent)
            }
        }
        // Just under the limit is only a range matter.
        assertFalse(signal(179.0, 119.0)!!.urgent)
        assertNull(signal(179.0, 119.0, range = null))
    }

    @Test fun `insufficient or excluded records never imply a signal`() {
        assertNull(homeBloodPressureSignal(listOf(reading(142.0,88.0)), mine, nowMs))
        assertNull(homeBloodPressureSignal(List(3) { reading(142.0,null) }, mine, nowMs))
        assertNull(homeBloodPressureSignal(listOf(reading(142.0,88.0), reading(140.0,85.0), reading(138.0,80.0).copy(unit="cups",canonical_value=null,canonical_value2=null,canonical_status="unconvertible")), mine, nowMs))
    }

    @Test fun aSingleUrgentReadingPromptsWithOrWithoutARange() {
        listOf(null, mine).forEach { range ->
            val sig = homeBloodPressureSignal(listOf(reading(190.0, 125.0)), range, nowMs)!!
            assertTrue(sig.urgent)
            assertTrue(sig.elevated)
            assertEquals("Very high reading (180/120 or above). If you feel unwell, get medical help.", sig.headline)
        }
        // A single reading just under the limit is still no signal.
        assertNull(homeBloodPressureSignal(listOf(reading(179.0, 119.0)), mine, nowMs))
    }

    @Test fun anUrgentReadingOlderThan48HoursNoLongerPrompts() {
        val later = java.time.Instant.parse("2026-09-10T08:00:00Z").toEpochMilli()
        assertNull(homeBloodPressureSignal(listOf(reading(190.0, 125.0)), null, later))
        // The range verdict (three readings) still applies to an old urgent reading; it just is not a prompt.
        val withRange = homeBloodPressureSignal(readings(190.0, 125.0), mine, later)!!
        assertFalse(withRange.urgent)
        assertEquals("Latest blood pressure reading is above your range", withRange.headline)
        // Exactly 48 hours is still fresh.
        assertTrue(homeBloodPressureSignal(listOf(reading(190.0, 125.0)), null, java.time.Instant.parse("2026-09-09T08:00:00Z").toEpochMilli())!!.urgent)
    }

    @Test fun theUrgentEvidenceNamesTheReadingAndItsDate() {
        val sig = homeBloodPressureSignal(listOf(reading(190.0, 125.0)), null, nowMs)!!
        assertEquals("latest 190/125 · ${fmtDate("2026-09-07T08:00:00Z")}", sig.evidence)
    }
}
