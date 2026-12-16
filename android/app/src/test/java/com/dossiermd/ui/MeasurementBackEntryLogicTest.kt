package com.dossiermd.ui

import java.net.URLDecoder
import java.time.Instant
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Test

// TWIN vectors: web/src/lib/measurementBackEntry.test.ts ↔ iOS
// MeasurementBackEntryLogicTests.swift — every literal copied unchanged.
class MeasurementBackEntryLogicTest {
    private fun at(iso: String) = Instant.parse(iso).toEpochMilli()
    private val london = ZoneId.of("Europe/London")
    private val later = at("2026-10-26T12:00:00Z")

    @Test fun advancesThroughMidnightAndClampsToNow() {
        assertEquals(
            MeasurementEntryTime(at("2026-10-15T23:00:00Z"), "2026-10-16", "00:00", 60),
            nextMeasurementTime(at("2026-10-15T22:59:00Z"), at("2026-10-16T12:00:00Z"), london),
        )
        assertEquals(
            at("2026-10-16T12:00:00Z"),
            nextMeasurementTime(at("2026-10-16T11:59:45Z"), at("2026-10-16T12:00:00Z"), london).instantMs,
        )
    }

    @Test fun advancementTable() {
        val cases = listOf(
            listOf("Europe/London", "2026-03-29T00:59:00Z", "2026-03-29T01:00:00Z", "2026-03-29", "02:00", 60),
            listOf("Europe/London", "2026-10-25T00:59:00Z", "2026-10-25T01:00:00Z", "2026-10-25", "01:00", 0),
            listOf("Asia/Kathmandu", "2026-10-15T18:14:00Z", "2026-10-15T18:15:00Z", "2026-10-16", "00:00", 345),
            listOf("America/Los_Angeles", "2026-10-16T06:59:00Z", "2026-10-16T07:00:00Z", "2026-10-16", "00:00", -420),
            listOf("UTC", "2026-10-15T08:15:00Z", "2026-10-15T08:16:00Z", "2026-10-15", "08:16", 0),
        )
        for (c in cases) {
            assertEquals(
                MeasurementEntryTime(at(c[2] as String), c[3] as String, c[4] as String, c[5] as Int),
                nextMeasurementTime(at(c[1] as String), later, ZoneId.of(c[0] as String)),
            )
        }
    }

    @Test fun keepsTheExactInstantWhenNowIsTheCap() {
        val now = at("2026-10-16T12:00:30Z")
        assertEquals(MeasurementEntryTime(now, "2026-10-16", "13:00", 60), nextMeasurementTime(now, now, london))
    }

    @Test fun accountZoneDecidesTheDay() {
        assertEquals("12:45", nextMeasurementTime(at("2026-10-16T06:59:00Z"), later, ZoneId.of("Asia/Kathmandu")).time)
        assertEquals("2026-10-16", nextMeasurementTime(at("2026-10-16T06:59:00Z"), later, ZoneId.of("America/Los_Angeles")).date)
    }

    @Test fun rejectsAGapAndRepresentsBothRepeatedHourChoices() {
        assertEquals(emptyList<MeasurementEntryTime>(), measurementTimeOptions("2026-03-29", "01:30", london))
        assertEquals(
            listOf(at("2026-10-25T00:30:00Z") to 60, at("2026-10-25T01:30:00Z") to 0),
            measurementTimeOptions("2026-10-25", "01:30", london).map { it.instantMs to it.offsetMinutes },
        )
        assertEquals(emptyList<MeasurementEntryTime>(), measurementTimeOptions("2026-02-30", "12:00", london))
    }

    @Test fun namesOneInstantForAnOrdinaryTime() {
        assertEquals(
            listOf(MeasurementEntryTime(at("2026-10-15T07:15:00Z"), "2026-10-15", "08:15", 60)),
            measurementTimeOptions("2026-10-15", "08:15", london),
        )
        assertEquals(
            listOf(MeasurementEntryTime(at("2026-10-15T18:15:00Z"), "2026-10-16", "00:00", 345)),
            measurementTimeOptions("2026-10-16", "00:00", ZoneId.of("Asia/Kathmandu")),
        )
    }

    @Test fun invalidInputsYieldNoCandidate() {
        for ((date, time) in listOf("2026-10-15" to "24:00", "2026-10-15" to "8:15", "2026-13-01" to "08:00",
            "" to "08:00", "2026-10-15" to "", "2026-10-15" to "08:60")) {
            assertEquals("$date $time", emptyList<MeasurementEntryTime>(), measurementTimeOptions(date, time, london))
        }
    }

    @Test fun daySummary() {
        assertEquals("3 of 5 readings saved. Retry the remaining 2.", measurementDaySummary(5, 3, 0))
        assertEquals("2 of 5 readings confirmed. 1 saved on this device — waiting to sync. Retry the remaining 2.", measurementDaySummary(5, 2, 1))
        assertEquals("2 of 5 readings confirmed. 2 saved on this device — waiting to sync. 1 entry needs review.", measurementDaySummary(5, 2, 2, 1))
        assertEquals("0 of 1 reading saved. Retry the remaining 1.", measurementDaySummary(1, 0, 0))
        assertEquals("1 of 1 reading saved.", measurementDaySummary(1, 1, 0))
        assertEquals("0 of 0 readings saved.", measurementDaySummary(0, 0, 0))
        assertEquals("100 of 100 readings saved.", measurementDaySummary(100, 100, 0))
        assertEquals("0 of 5 readings confirmed. 5 saved on this device — waiting to sync.", measurementDaySummary(5, 0, 5))
        assertEquals("3 of 5 readings confirmed. 2 entries need review.", measurementDaySummary(5, 3, 0, 2))
    }

    @Test fun sharedCopy() {
        assertEquals(100, MAX_DAY_READINGS)
        assertEquals("Reading saved. Add the next reading.", READING_SAVED_NEXT)
        assertEquals("Saved on this device — waiting to sync.", READING_SAVED_ON_DEVICE)
        assertEquals("This time doesn't exist in your timezone. Choose another time.", MEASUREMENT_TIME_GAP)
        assertEquals("Choose the time offset for this repeated hour.", MEASUREMENT_OFFSET_REQUIRED)
        assertEquals("Measurement time can't be in the future.", MEASUREMENT_FUTURE_TIME)
        assertEquals("File import isn't available here. You can still enter readings above.", IMPORT_UNAVAILABLE)
        assertEquals("Importing for Bob. Check the preview: the file may contain other measurements.", importForPersonBanner("Bob"))
    }

    @Test fun offsetLabels() {
        assertEquals(listOf("UTC+01:00", "UTC+00:00", "UTC+05:45", "UTC-07:00", "UTC-09:30"),
            listOf(60, 0, 345, -420, -570).map(::utcOffsetLabel))
    }

    @Test fun importContextDecodesToTheSameValues() {
        val path = measurementImportPath("m1", "other:Ketones & AM")
        assertEquals("import-data?member=m1&metric=other%3AKetones%20%26%20AM", path)
        val query = path.substringAfter('?').split('&').associate {
            val (k, v) = it.split('=')
            k to URLDecoder.decode(v, "UTF-8")
        }
        assertEquals(mapOf("member" to "m1", "metric" to "other:Ketones & AM"), query)
    }

    @Test fun readingRouteKeepsAnExplicitEmptyUnitAndEncodesTheSeries() {
        assertEquals("person/m1/reading?metric=other%3AKetones%20%26%20AM&mode=day&unit=mmol%2FL",
            readingRoute("m1", "other:Ketones & AM", MeasurementEntryMode.DAY, "mmol/L"))
        assertEquals("person/m1/reading?metric=weight&mode=single&unit=", readingRoute("m1", "weight", MeasurementEntryMode.SINGLE, ""))
        assertEquals("person/m1/reading?metric=weight&mode=single", readingRoute("m1", "weight", MeasurementEntryMode.SINGLE, null))
    }

    @Test fun timeProblemCopy() {
        assertEquals(MEASUREMENT_TIME_GAP, measurementTimeProblem(0, false))
        assertEquals(MEASUREMENT_OFFSET_REQUIRED, measurementTimeProblem(2, false))
        assertEquals(null, measurementTimeProblem(1, true))
    }
}
