package com.dossiermd.ui

import org.junit.Before
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Test

/** Regression: five screens each built a raw `DateTimeFormatter.ofPattern` short-date
 *  label, two hardcoding "MMM d" and two "d MMM" — disagreeing with each other and ignoring the
 *  account's date-format setting. [fmtShortDate] is the one definition now shared by all of them. */
class DateFormatShortDateTest {
    private lateinit var previous: FormatContext
    private var previousZone: String? = null
    @Before fun setup() {
        previous = DateFormatPrefs.context; previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB"), DisplayRuntime("en-US", "UTC"))
    }
    @After fun teardown() {
        DateFormatPrefs.apply(AccountFormatPreferences(previous.country, previous.dateStyle, previous.timeStyle, previousZone))
    }

    @Test(timeout = 10_000) fun monthFirstAccountUsesMonthDay() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", date_style = "mdy"), DisplayRuntime("en-US", "UTC"))
        assertEquals("Jun 28", fmtShortDate("2026-06-28"))
    }

    @Test(timeout = 10_000) fun dayFirstAccountUsesDayMonth() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", date_style = "dmy"), DisplayRuntime("en-US", "UTC"))
        assertEquals("28 Jun", fmtShortDate("2026-06-28"))
    }

    @Test(timeout = 10_000) fun defaultAccountIsDayFirst() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", date_style = "auto"), DisplayRuntime("en-US", "UTC"))
        assertEquals("28 Jun", fmtShortDate("2026-06-28"))
    }

    @Test(timeout = 10_000) fun blankAndUnparseableInputsAreHandled() {
        assertEquals("", fmtShortDate(null))
        assertEquals("", fmtShortDate(""))
        assertEquals("Date unavailable", fmtShortDate("not-a-date"))
    }
}
