package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Test

class ManualReadingHistoryTest {
    private fun reading(id: String, stamp: String) = canonicalReadingFixture(MeasurementOut(id, "mem-1", "weight", "kg", stamp, 80.0))

    @Test fun offsetTimestampsUseChronologicalOrderForTheLatestReading() {
        val rows = listOf(reading("older", "2026-09-08T01:00:00+03:00"), reading("latest", "2026-09-07T23:00:00Z"))
        assertEquals(listOf("older", "latest"), manualReadingHistory(rows, "mem-1", "weight", "kg", null,
            Instant.parse("2026-09-08T00:00:00Z")).map { it.id })
    }

    @Test fun windowUsesUtcInstantsIncludingExactBoundsAndRejectsInvalidDates() {
        val rows = listOf(
            reading("start", "2026-08-08T21:00:00-03:00"),
            reading("before", "2026-08-09T00:59:59+01:00"),
            reading("end", "2026-09-08T01:00:00+01:00"),
            reading("after", "2026-09-08T00:00:01Z"),
            reading("naive", "2026-09-07T12:00:00"),
            reading("date", "2026-09-01"),
            reading("invalid", "not a timestamp"),
        )
        assertEquals(listOf("start", "date", "naive", "end"), manualReadingHistory(rows, "mem-1", "weight", "kg", null,
            Instant.parse("2026-09-08T00:00:00Z")).map { it.id })
    }
}
