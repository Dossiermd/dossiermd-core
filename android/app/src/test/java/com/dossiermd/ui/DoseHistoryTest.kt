package com.dossiermd.ui

import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.LocalDate

/** TWIN: web lib/doseHistory.test.ts ↔ iOS DoseHistoryTests. */
class DoseHistoryTest {
    private fun day(iso: String) = LocalDate.parse(iso)
    private fun labels(start: String, end: String): List<Pair<Int, String>> {
        val first = day(start)
        val weeks = generateSequence(first.minusDays(first.dayOfWeek.value - 1L)) { it.plusDays(7) }.takeWhile { it <= day(end) }
            .map { monday -> (0L until 7L).map { monday.plusDays(it) } }.toList()
        return gridMonthLabels(weeks, first, day(end)).toList()
    }

    // A year back from 1 January starts on 1 January, in the week of Monday 29 December: "Dec" and "Jan" printed over each other.
    @Test fun aPartFirstWeekNeverPrintsTwoMonthsOnTopOfEachOther() {
        val year = labels("2026-01-01", "2027-01-01")
        assertEquals(listOf(0 to "Jan", 4 to "Feb", 8 to "Mar"), year.take(3))
        assertEquals(52 to "Jan", year.last())
        assertEquals(true, (1 until year.size).all { year[it].first - year[it - 1].first >= 3 })
        // Two days of November, then December: only December has room.
        assertEquals(listOf(1 to "Dec"), labels("2026-11-29", "2026-12-20"))
        // A month is named once, however its days fall.
        assertEquals(listOf(0 to "Sep"), labels("2026-09-01", "2026-09-07"))
    }

    @Test fun fiveWeeksAreWholeMondayWeeksEndingWithThisOne() {
        assertEquals(day("2026-11-30"), doseHistoryStart("5w", day("2027-01-01")))
        assertEquals(day("2026-11-30"), doseHistoryStart("5w", day("2026-12-28")))
        assertEquals(day("2026-11-30"), doseHistoryStart("5w", day("2027-01-03")))
        assertEquals(day("2026-01-01"), doseHistoryStart("1y", day("2027-01-01")))
        assertEquals(null, doseHistoryStart("all", day("2027-01-01")))
    }

    @Test fun aPartlyTakenDayIsNotAMissedOne() {
        assertEquals(listOf(DoseDayLook.ALL, DoseDayLook.SOME, DoseDayLook.MISSED, DoseDayLook.OFF, DoseDayLook.UNKNOWN),
            listOf(doseDayLook(2, 1), doseDayLook(1, 1), doseDayLook(1, 0), doseDayLook(0, 0), doseDayLook(-1, 0)))
    }

    @Test fun aWeeklyItemWithNoStartReadsTheSameInTheCardAndTheGrid() {
        val weekly = com.dossiermd.data.SupplementOut(id = "s", member_id = "m", name = "N", frequency = "weekly")
        assertEquals("0 taken · not scheduled", doseDaySummary(weekly, emptyList(), "2026-12-29", false, "2027-01-01"))
        assertEquals("0 of 1 dose taken", doseDaySummary(weekly, emptyList(), "2026-12-25", false, "2027-01-01"))
    }

    @Test fun anItemWithNoStartDateStartsOnItsFirstDoseTakenNotOnASkip() {
        val item = com.dossiermd.data.SupplementOut(id = "s", member_id = "m", name = "N", ended_on = "2026-12-30")
        fun dose(day: String, status: String = "taken") = com.dossiermd.data.SupplementIntakeOut(id = day, supplement_id = "s", member_id = "m", taken_on = day, status = status)
        val doses = listOf(dose("2026-12-28"), dose("2026-12-25", "skipped"), dose("2026-12-27"))
        assertEquals("2026-12-27", effectiveStart(item, doses, "2027-01-01"))
        assertEquals("2027-01-01", effectiveStart(item, emptyList(), "2027-01-01"))
        assertEquals(listOf(true, false, false, true), listOf("2026-12-26", "2026-12-27", "2026-12-30", "2026-12-31").map { outsideRegimen(item, "2026-12-27", it) })
    }

    @Test fun theLeadingFigureCountsOnlyDaysThatCount() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "Europe/London", date_style = "dmy", time_style = "h24"))
        try {
            val days = listOf("2026-12-29" to DoseDayLook.OFF, "2026-12-30" to DoseDayLook.MISSED, "2026-12-31" to DoseDayLook.SOME, "2027-01-01" to DoseDayLook.ALL)
            assertEquals("1 of 3 days" to "all doses taken, since 30 Dec · 1 dose skipped", doseHistorySummary(days, false, 1, "2027-01-01"))
            assertEquals("1 day" to "with a dose, since 1 Jan", doseHistorySummary(days.takeLast(1), true, 0, "2027-01-01"))
            assertEquals("No doses in this period" to null, doseHistorySummary(days.take(1), true, 0, "2027-01-01"))
            assertEquals("No days to count in this period" to null, doseHistorySummary(days.take(1), false, 0, "2027-01-01"))
        } finally { DateFormatPrefs.clear() }
    }
}
