package com.dossiermd.ui

import com.dossiermd.data.*
import org.junit.Assert.*
import org.junit.Test
import java.time.LocalDate

class MeSummaryTest {
    @Test fun `Me selects own identity rather than first household member`() {
        val other = MemberDto("other", "Relative")
        assertNull(meProfile(listOf(other), "user"))
        val mine = MemberDto("mine", "Me", user_id = "user")
        assertEquals(mine, meProfile(listOf(other, mine), "user"))
    }
    @Test fun `Me sleep uses logged nights and excludes old and future nights`() {
        val today = LocalDate.of(2026,9,7)
        fun sleep(id: String, night: String, minutes: Double) = SleepEntryOut(id, "me", night, duration_min = minutes)
        val rows = meVitals(emptyList(), listOf(sleep("a","2026-09-06",360.0), sleep("b","2026-09-06",480.0),
            sleep("c","2026-09-07",396.0), sleep("old","2026-08-01",100.0), sleep("future","2026-09-08",100.0)), today)
        assertEquals("6h 48m", rows.last().value)
        assertEquals(listOf(420.0,396.0), rows.last().points)
    }
    @Test fun `Me vitals retain old vault readings without deriving a fresh value`() {
        val readings = listOf(MeasurementOut("a","me","weight","kg","2026-09-06T00:00:00Z",71.2),
            MeasurementOut("b","me","weight","lb","2026-09-07T00:00:00Z",156.0))
        assertEquals("—", meVitals(readings, emptyList(), LocalDate.of(2026,9,7)).first().value)
    }
}
