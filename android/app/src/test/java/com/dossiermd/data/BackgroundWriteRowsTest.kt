package com.dossiermd.data

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Which device-sync rows can go up keyless. The server takes a keyless measurement write only from
 * a request marked `X-DossierMD-Background-Write: 1`, and even then refuses the WHOLE batch (428
 * `vault_locked`) when one row replaces a reading of a custom series, which it can match only with
 * the family's keys (`tests/test_tno_one_way_measurements.py`). Plain JVM: no Android.
 */
class BackgroundWriteRowsTest {
    private fun row(metric: String, custom: String? = null, overwrite: Boolean) = MeasurementCreate(
        member_id = "mem-1",
        metric_type = metric,
        value = 1.0,
        custom_metric = custom,
        overwrite = overwrite,
    )

    @Test fun onlyReplacingACustomSeriesOrADayTotalNeedsTheFamilysKeys() {
        assertTrue(needsVaultKeysToReplace(row("other", "sleep", overwrite = true)))
        // A custom reading that replaces nothing is filed keyless.
        assertFalse(needsVaultKeysToReplace(row("other", "sleep", overwrite = false)))
        // A day's total grows until the day is over; without keys the server keeps the first figure.
        assertTrue(needsVaultKeysToReplace(row("steps", overwrite = true)))
        assertTrue(needsVaultKeysToReplace(row("screen_time", overwrite = true)))
        assertFalse(needsVaultKeysToReplace(row("steps", overwrite = false)))
        // Any other first-class reading is final once taken.
        assertFalse(needsVaultKeysToReplace(row("heart_rate", overwrite = true)))
        assertFalse(needsVaultKeysToReplace(row("blood_glucose", overwrite = true)))
    }

    /** Screen time also goes up without keys (finished days), which the server refuses for a custom
     *  series: its rows must stay the first-class `screen_time` metric. */
    @Test fun screenTimeRowsAreFirstClassReplacements() {
        val zone = ZoneId.of("Europe/Berlin")
        val drafts = screenTimeDrafts(
            listOf(LocalDate.of(2026, 11, 29) to 185, LocalDate.of(2026, 11, 30) to 0),
            memberId = "mem-1",
            zone = zone,
            until = Instant.parse("2026-11-30T07:00:00Z"),
        )
        assertEquals(listOf("screen_time", "screen_time"), drafts.map { it.metric_type })
        assertTrue(drafts.all { it.custom_metric == null && it.overwrite && it.source == "device" && it.unit == "min" })
        assertEquals(listOf(185.0, 0.0), drafts.map { it.value })
        // Local noon, or the sync's time before noon: on the day itself in UTC too, where local
        // midnight east of Greenwich is the day before.
        assertEquals(listOf("2026-11-29T11:00:00Z", "2026-11-30T07:00:00Z"), drafts.map { it.measured_at })
        assertEquals(listOf("2026-11-29", "2026-11-30"), drafts.map { it.total_day })
    }
}
