package com.dossiermd.ui

import com.dossiermd.data.CycleLogOut
import com.dossiermd.data.PregnancyOut
import java.time.LocalDate
import org.junit.Assert.*
import org.junit.Test

class EstimatePresentationTest {
    private val today = LocalDate.of(2026, 10, 8)
    private fun pregnancy(days: Long) = PregnancyOut("p", "m", due_date = today.plusDays(days).toString(), started_on = "2026-01-01", active = true)

    @Test fun pastDueEstimateNamesThePastDateAndOffersRecordReview() {
        val p = pregnancy(-100)
        assertEquals("Estimated due date 100 days ago · Review pregnancy record", pregnancyCard(listOf(p), today)?.body)
        val summary = pregnancySummary(listOf(p), today)
        assertTrue(summary.status.contains("Estimated due date 100 days ago"))
        assertTrue(summary.status.contains("Review pregnancy record"))
        assertNull(summary.value)
    }
    @Test fun estimateDueTodayIsExplicit() = assertEquals("Estimated due date today", pregnancyCard(listOf(pregnancy(0)), today)?.body)
    @Test fun futureEstimateNamesItsUncertainty() = assertEquals("Estimated due date in 2 days", pregnancyCard(listOf(pregnancy(2)), today)?.body)
    @Test fun overdueCycleSummaryCannotProduceANegativeCountdown() {
        val summary = cycleSummary(listOf(CycleLogOut("c", "m", "2026-07-01", "medium")), emptyList(), null, today)
        assertTrue(summary.status.contains("Period estimate"))
        assertNull(summary.value)
        assertNull(summary.unit)
    }
}
