package com.dossiermd.ui

import com.dossiermd.data.ImmunizationOut
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The immunisation schedule stops inventing clinical claims:
 *   - "0 Recorded" sat above four recorded doses;
 *   - every infant vaccine read OVERDUE for an 8-year-old;
 *   - a 47-year-old was told he is overdue for rotavirus;
 *   - a 34-year-old with no date of birth saw the whole infant schedule stamped UPCOMING.
 *
 * TWIN: web `src/lib/immunizations.ts`, iOS `Screens/ImmunizationsScreen.swift`, and the offline
 * viewer via `viewer/src/sections/Immunizations.tsx`. Keep the rules identical.
 *
 * These tests assert BEHAVIOUR, never the `maxMonths` numbers themselves: the ceilings are
 * clinical reference data pending clinical review and a clinical review must be able to move
 * any one of them without breaking this suite.
 */
class ImmunizationScheduleTest {

    private fun dose(code: String, n: Int?, on: String = "2026-01-01") =
        ImmunizationOut(
            id = "$code-$n-$on", member_id = "m1", vaccine_code = code,
            dose_number = n, given_on = on,
        )

    private fun yr(n: Int) = n * 12

    @Test
    fun `a 47-year-old is not overdue for rotavirus`() {
        val rv = scheduleStatus(emptyList(), yr(47)).filter { it.vaccine.code == "rv" }
        assertTrue("the catalog must still emit a row for every dose", rv.isNotEmpty())
        assertTrue(
            "an infant series must leave the schedule once its window has closed",
            rv.all { it.status == DoseStatus.NOT_APPLICABLE },
        )
    }

    @Test
    fun `an 8-year-old is not overdue for the infant series`() {
        val out = scheduleStatus(emptyList(), yr(8))
        assertTrue(
            out.filter { it.vaccine.code in listOf("rv", "hib", "pcv") }
                .none { it.status == DoseStatus.OVERDUE },
        )
        // The ceiling is a comparison, not a blanket mute. Two rows must still read OVERDUE at 8:
        // MMR dose 2 (recommended at 4 years, no upper bound at all) and Polio dose 4 (recommended
        // at 4 years, with a ceiling this child is nowhere near).
        assertTrue(out.any { it.vaccine.code == "mmr" && it.status == DoseStatus.OVERDUE })
        assertTrue(out.any { it.vaccine.code == "ipv" && it.status == DoseStatus.OVERDUE })
    }

    @Test
    fun `with no date of birth the schedule says so instead of guessing`() {
        val out = scheduleStatus(emptyList(), null)
        assertTrue(
            "'Upcoming' is a claim about the future we cannot make with no DOB",
            out.none { it.status == DoseStatus.UPCOMING },
        )
        assertTrue(out.all { it.status == DoseStatus.UNKNOWN })
    }

    @Test
    fun `a recorded dose is still given even with no date of birth`() {
        val out = scheduleStatus(listOf(dose("hepb", 1)), null)
        val hepb = out.filter { it.vaccine.code == "hepb" }
        assertEquals(DoseStatus.GIVEN, hepb[0].status)
        assertEquals(DoseStatus.UNKNOWN, hepb[1].status)
    }

    @Test
    fun `a recorded dose is credited to its own dose number`() {
        val hepb = scheduleStatus(listOf(dose("hepb", 3)), 24).filter { it.vaccine.code == "hepb" }
        assertEquals(DoseStatus.GIVEN, hepb[2].status)
        assertEquals("2026-01-01", hepb[2].givenOn)
        assertFalse(
            "dose 1 was never given and must not be credited",
            hepb[0].status == DoseStatus.GIVEN,
        )
    }

    @Test
    fun `a recorded dose with no dose number still falls back to order`() {
        val hepb = scheduleStatus(
            listOf(dose("hepb", null, "2026-01-01"), dose("hepb", null, "2026-02-01")), 24,
        ).filter { it.vaccine.code == "hepb" }
        assertEquals(DoseStatus.GIVEN, hepb[0].status)
        assertEquals("2026-01-01", hepb[0].givenOn)
        assertEquals(DoseStatus.GIVEN, hepb[1].status)
        assertEquals("2026-02-01", hepb[1].givenOn)
    }

    @Test
    fun `a numbered dose does not steal the slot an unnumbered one falls into`() {
        // One record says "dose 3"; one says nothing. The numbered one takes dose 3 and the
        // unnumbered one fills the first slot still free — never the slot already claimed.
        val hepb = scheduleStatus(
            listOf(dose("hepb", 3, "2026-01-01"), dose("hepb", null, "2026-02-01")), 24,
        ).filter { it.vaccine.code == "hepb" }
        assertEquals(DoseStatus.GIVEN, hepb[0].status)
        assertEquals("2026-02-01", hepb[0].givenOn)
        assertEquals(DoseStatus.GIVEN, hepb[2].status)
        assertEquals("2026-01-01", hepb[2].givenOn)
    }

    @Test
    fun `a dose that was actually given outranks a closed window`() {
        // A fact beats a catalog. A 47-year-old who HAS a rotavirus record still sees it as given.
        val rv = scheduleStatus(listOf(dose("rv", 1)), yr(47)).filter { it.vaccine.code == "rv" }
        assertEquals(DoseStatus.GIVEN, rv[0].status)
        assertEquals(DoseStatus.NOT_APPLICABLE, rv[1].status)
    }

    @Test
    fun `every recorded dose is counted, even one the catalog does not know`() {
        val records = listOf(dose("hepb", 1), dose("hepb", 2), dose("mmr", 1), dose("bcg", 1))
        val summary = summarize(scheduleStatus(records, 24), records)
        assertEquals("the Recorded tile counts RECORDS; four were recorded", 4, summary.recorded)
        assertEquals("only three of them matched a catalog dose", 3, summary.given)
    }

    @Test
    fun `every status has a label and none of them is blank`() {
        for (status in DoseStatus.entries) {
            val label = STATUS_LABEL[status]
            assertTrue("no label for $status", !label.isNullOrBlank())
        }
    }
}
