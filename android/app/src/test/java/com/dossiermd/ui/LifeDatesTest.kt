package com.dossiermd.ui

import com.dossiermd.data.MemberDto
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Twins: web/src/lib/lifeDates.test.ts and iOS LifeDatesTests.swift (the same table). */
class LifeDatesTest {
    private val today = "2026-09-25"
    private fun problem(date: String = "", year: String = "", deceased: Boolean = false, died: String = "", approximate: Boolean = false) =
        lifeDatesProblem(date, year, deceased, died, approximate, today)

    private val futureYear = LifeDatesProblem("birth_year", "Birth year can't be in the future.")
    private val futureBirth = LifeDatesProblem("birth_date", "Date of birth can't be in the future.")
    private val futureDeath = LifeDatesProblem("deceased_on", "Date of passing can't be in the future.")
    private val beforeBirth = LifeDatesProblem("deceased_on", "Date of passing can't be before the date of birth.")
    private val tooOld = "This person would be over 120 years old. Mark them as deceased or correct when they were born."

    @Test fun impossibleDatesAreFlagged() {
        assertEquals(futureYear, problem(year = "2028"))
        assertEquals(futureBirth, problem(date = "2026-10-25"))
        assertEquals(LifeDatesProblem("birth_year", tooOld), problem(year = "1850"))
        assertEquals(LifeDatesProblem("birth_date", tooOld), problem(date = "1905-12-31", year = "1905"))
        assertEquals(futureDeath, problem(deceased = true, died = "2026-10-25"))
        assertEquals(beforeBirth, problem(date = "2000-01-01", year = "2000", deceased = true, died = "1990-01-01"))
        assertEquals(beforeBirth, problem(year = "1960", deceased = true, died = "1959-12-31", approximate = true))
        assertEquals(beforeBirth, problem(date = "1950-06-01", deceased = true, died = "1950-03-01"))
    }

    @Test fun possibleAndUnfinishedDatesPass() {
        assertNull(problem())
        assertNull(problem(date = "1950-06-01", deceased = true, died = "1950-03-01", approximate = true))
        assertNull(problem(year = "1950", deceased = true, died = "1950-06-01", approximate = true))
        assertNull(problem(date = "1990-04-12", deceased = true, died = "1990-04-12"))
        assertNull(problem(year = "1906"))
        assertNull(problem(year = "19"))
        assertNull(problem(date = "0019-05-01", year = "0019"))
        assertNull(problem(year = "1850", deceased = true))
        assertNull(problem(date = today, year = "2026"))
        assertNull(problem(year = "1940", deceased = true, died = today))
        assertNull(problem(date = "2001-01-01", died = "2000-01-01"))
        assertNull(problem(year = "1940", deceased = true))
    }

    @Test fun theFirstProblemWinsInTheServersOrder() {
        assertEquals(futureYear, problem(date = "2030-01-01", year = "2030", deceased = true, died = "2029-01-01"))
        assertEquals(futureBirth, problem(date = "2030-01-01", deceased = true, died = "2031-01-01"))
        assertEquals(futureDeath, problem(year = "1950", deceased = true, died = "2031-01-01"))
    }

    @Test fun storedDatesCountAsUnchangedOnlyWhileAllOfThemAre() {
        val member = MemberDto("m", "Ada", birth_year = 1850)
        assertTrue(lifeDatesUnchanged(member, "", "1850", false, "", false))
        assertFalse(lifeDatesUnchanged(member, "", "1851", false, "", false))
        assertFalse(lifeDatesUnchanged(member, "", "1850", true, "", false))
        val late = member.copy(is_deceased = true, deceased_on = "1840-01-01", deceased_on_approximate = true)
        assertTrue(lifeDatesUnchanged(late, "", "1850", true, "1840-01-01", true))
        assertFalse(lifeDatesUnchanged(late, "", "1850", true, "1840-01-01", false))
    }
}
