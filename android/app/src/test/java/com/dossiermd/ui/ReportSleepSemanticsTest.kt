package com.dossiermd.ui

import com.dossiermd.data.ReportSleepSummary
import com.dossiermd.data.ReportSleepNight
import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

// TWIN: ios/DossierMDTests/ReportSleepSemanticsTests.swift and ReportView.test.tsx.
class ReportSleepSemanticsTest {
    private val gson = Gson()
    private fun summary(json: String) = gson.fromJson(json, ReportSleepSummary::class.java)

    @Test fun oldCachedMeansAndRowsNeverClaimAsleep() {
        val old = summary("""{"nights_logged":1,"avg_duration_min":480,"nights":[]}""")
        assertEquals("Asleep time not recorded", reportSleepLabel(old))
        assertNull(reportSleepMinutes(old))
        val row = gson.fromJson("""{"night_of":"2026-07-02","duration_min":480}""", ReportSleepNight::class.java)
        assertEquals(listOf("Asleep time not recorded"), reportSleepNightLines(row))
    }

    @Test fun fallbackAndMixedSummaryStaySeparate() {
        // The server always sends nights; a Gson-decoded omission would be null and copy() NPEs.
        val fallback = summary("""{"nights_logged":3,"eligible_nights":0,"avg_in_bed_min":480,"in_bed_nights":3,"nights":[]}""")
        assertEquals("Time in bed — asleep time not recorded", reportSleepLabel(fallback))
        assertEquals(480.0, reportSleepMinutes(fallback)!!, 0.0)
        assertEquals("0 eligible asleep nights · 3 timed nights", reportSleepCounts(fallback))
        val mixed = fallback.copy(eligible_nights = 2, avg_duration_min = 405.0)
        assertEquals("Avg time asleep", reportSleepLabel(mixed))
        assertEquals(405.0, reportSleepMinutes(mixed)!!, 0.0)
        assertEquals("2 eligible asleep nights · 3 timed nights", reportSleepCounts(mixed))
    }

    @Test fun knownInconsistentAndLegacyTotalsAreLabelled() {
        val row = ReportSleepNight("2026-07-02", duration_min = 600.0,
            duration_basis = "device", in_bed_min = 480.0)
        assertEquals(listOf("Recorded asleep 10h", "Time in bed 8h",
            "Recorded asleep time exceeds time in bed — excluded from calculations."), reportSleepNightLines(row))
        assertEquals(listOf("Asleep time not recorded", "Time in bed 8h",
            "Earlier recorded total 8h"), reportSleepNightLines(row.copy(duration_min = null, duration_basis = "unknown", legacy_duration_min = 480.0)))
        assertEquals(listOf("Reported asleep 7h"), reportSleepNightLines(row.copy(duration_min = 420.0, duration_basis = "reported", in_bed_min = null)))
    }

    @Test fun repairedOuraDeviceTotalStaysEstablishedAlongsideEarlierTotal() {
        val row = ReportSleepNight("2026-07-02", duration_min = 180.0,
            duration_basis = "device", in_bed_min = 480.0, legacy_duration_min = 180.0)
        assertEquals(listOf("Recorded asleep 3h", "Time in bed 8h", "Earlier recorded total 3h"),
            reportSleepNightLines(row))
    }
}
