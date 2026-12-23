package com.dossiermd.ui

import com.dossiermd.data.*
import java.time.Instant
import java.time.temporal.ChronoUnit
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The rule vectors are shared with web `tileSeries.test.ts` and iOS `TileSeriesTests.swift`. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TileSeriesTest {
    private val api = FakeApi()
    private val base = "families/$FAMILY_ID"
    @After fun close() { api.stop(); OfflineState.markOnline() }

    private val covered = RollupCoverage(complete = true)
    private fun bucket(day: String, metric: String = "blood_glucose", custom: String? = null, mean: Double? = 6.0, total: Double? = 1728.0,
                       unit: String? = "mmol/L", count: Int = 288, nTotal: Int = count, excluded: Int = 0) =
        MeasurementDailyOut("m", metric, custom_metric = custom, day = day, grain = "day", hour = -1, count = count, n_total = nTotal,
            excluded_unconvertible = excluded, mean = mean, min = mean, max = mean, total = total, unit = unit)
    private fun reading(metric: String = "blood_glucose", value: Double = 6.2, unit: String = "mmol/L", custom: String? = null,
                        at: String = "2026-11-05T08:00:00Z", id: String = "r") =
        MeasurementOut(id, "m", metric, unit, at, value, source = "manual", custom_metric = custom).let(::canonicalReadingFixture)

    @Test fun theWindowIsTheRawReadsNinetyDaysAsUtcDates() =
        assertEquals("2026-08-08" to "2026-11-06", tileFetchWindow(java.time.OffsetDateTime.parse("2026-11-05T23:30:00-05:00").toInstant()))

    @Test fun aLineIsOnePointADayOfItsOwnSeriesOldestFirst() = assertEquals(listOf(6.0, 7.0), bucketTileLine(listOf(
        bucket("2026-11-05", mean = 7.0), bucket("2026-11-05", "weight", mean = 70.0, unit = "kg"), bucket("2026-11-04", mean = 6.0)),
        reading(), null).values)

    @Test fun aCumulativeLineIsDailyTotals() = assertEquals(listOf(8000.0, 9000.0), bucketTileLine(listOf(
        bucket("2026-11-04", "steps", mean = 100.0, total = 8000.0, unit = "steps"),
        bucket("2026-11-05", "steps", mean = 120.0, total = 9000.0, unit = "steps")), reading("steps", 1.0, "steps"), null).values)

    @Test fun eachPointIsConvertedOnce() = assertEquals(180.16,
        bucketTileLine(listOf(bucket("2026-11-04", mean = 10.0, total = 2880.0)), reading(), "mg/dL").values.single(), 0.05)

    @Test fun countsCoverTheWholeWindow() {
        val line = bucketTileLine(listOf(bucket("2026-08-20", nTotal = 10, excluded = 2), bucket("2026-11-05", nTotal = 5)), reading(), null)
        assertEquals(15 to 2, line.count to line.excluded)
    }

    @Test fun anExclusionOnlyDayIsNoPoint() {
        val line = bucketTileLine(listOf(bucket("2026-11-04", mean = null, total = null, unit = null, count = 0, nTotal = 3, excluded = 3)
            .copy(unavailable_reason = "no_convertible_values"), bucket("2026-11-05", mean = 7.0)), reading(), null)
        assertEquals(listOf(7.0) to 3, line.values to line.excluded)
    }

    @Test fun customScalesAndLegacySpellingsStayApart() {
        assertEquals(listOf(40.0), bucketTileLine(listOf(bucket("2026-11-04", "other", "hrv", mean = 40.0, unit = "ms"),
            bucket("2026-11-05", "hrv", mean = 44.0, unit = "ms")), reading("other", 40.0, "ms", "hrv"), null).values)
        assertEquals(listOf(7.0), bucketTileLine(listOf(bucket("2026-11-04", "other", "mood", mean = 7.0, unit = "/10"),
            bucket("2026-11-05", "other", "mood", mean = 70.0, unit = "%")), reading("other", 7.0, "/10", "mood"), null).values)
    }

    @Test fun bucketsDrawOnlyWhenWholeAndInOneUnit() {
        val days = listOf(bucket("2026-11-05"))
        assertTrue(tileBucketsDraw(covered, days))
        assertFalse(tileBucketsDraw(covered.copy(complete = false), days))
        assertFalse(tileBucketsDraw(covered.copy(rebuilding = true), days))
        assertFalse(tileBucketsDraw(covered.copy(truncated = true), days))
        assertFalse(tileBucketsDraw(covered, days + bucket("2026-11-03").copy(mixed_units = true)))
        assertFalse(tileBucketsDraw(null, days))
    }

    @Test fun aSeriesTheIndexHoldsWholeIsDrawnFromItsReadings() {
        val rows = listOf(reading(at = "2026-11-04T08:00:00Z", id = "a"), reading(id = "b"))
        assertNull(lineDays(rows, null))
        assertNull(lineDays(rows, listOf(bucket("2026-11-04", count = 1), bucket("2026-11-05", count = 1))))
        assertEquals(1, lineDays(rows, listOf(bucket("2026-11-05", count = 288)))?.size)
        assertEquals(emptyList<MeasurementDailyOut>(), lineDays(rows, emptyList()))
    }

    // ── the person page's one read ─────────────────────────────────────────

    private val now = Instant.now().truncatedTo(ChronoUnit.SECONDS)
    private fun index(complete: Boolean, vararg rows: MeasurementOut) =
        com.google.gson.Gson().toJson(MeasurementIndexOut(complete, rows.toList()))
    private val newest = reading(at = now.toString())
    private fun read() = runBlocking { api.repository().personReadings(FAMILY_ID, "m") }
    private fun rawReads() = api.requests.count { it == "GET $base/measurements" }
    private fun daily(coverage: String = """{"complete":true}""") = """{"coverage":$coverage,"days":[
        {"member_id":"m","metric_type":"blood_glucose","day":"2026-11-05","grain":"day","hour":-1,"count":288,"n_total":288,"mean":6.0,"min":4.0,"max":9.0,"total":1728.0,"unit":"mmol/L"}]}"""

    @Test fun aSmallHistoryIsOneRead() {
        api.on("$base/measurements/index", index(true, newest))
        assertEquals(PersonReadings(listOf(newest)), read())
        assertEquals(listOf("GET $base/measurements/index"), api.requests.toList())
    }

    @Test fun aDenseHistoryIsNeverReadInFull() {
        api.on("$base/measurements/index", index(false, newest)).on("$base/measurements/daily", daily())
        val got = read()
        assertEquals(listOf(newest), got.readings)
        assertEquals(listOf(288), got.days?.map { it.count })
        assertEquals(0, rawReads())
    }

    @Test fun bucketsThatCannotDrawLeaveTheRawRead() {
        api.on("$base/measurements/index", index(false, newest)).on("$base/measurements/daily", daily("""{"complete":true,"rebuilding":true}"""))
        val whole = listOf(reading(at = now.minusSeconds(60).toString(), id = "a"), newest)
        api.on("$base/measurements", com.google.gson.Gson().toJson(whole))
        assertEquals(PersonReadings(whole), read())
        assertEquals(1, rawReads())
    }

    @Test fun withoutBucketsOrTheRawWindowTheLatestFiguresStay() {
        api.on("$base/measurements/index", index(false, newest)).on("$base/measurements/daily", "{}", 500)
        api.on("$base/measurements", """{"detail":{"code":"raw_window_too_large"}}""", 422)
        assertEquals(PersonReadings(listOf(newest), emptyList()), read())
    }

    @Test fun aRefusalOfTheRawWindowIsNotHidden() {
        api.on("$base/measurements/index", index(false, newest)).on("$base/measurements/daily", "{}", 500)
        api.on("$base/measurements", """{"detail":"no"}""", 403)
        assertEquals(403, (runCatching { read() }.exceptionOrNull() as? retrofit2.HttpException)?.code())
    }

    @Test fun theNewestDayStaysOnTheChartWhereItsUtcMiddayIsTomorrow() {
        for ((zoneId, at, day) in listOf(
            Triple("America/New_York", "2026-11-06T01:00:00Z", "2026-11-06"), // 20:00 the evening before
            Triple("Pacific/Auckland", "2026-11-06T02:00:00Z", "2026-11-06"), // 15:00 the same day
        )) {
            val zone = java.time.ZoneId.of(zoneId)
            val now = Instant.parse(at)
            val shown = measurementFetchBounds(TimeRangeSel(preset = "14d"), zone, now)
            assertFalse(zoneId, measurementContains(bucketToPoint(bucket(day))!!.measured_at, shown))
            assertTrue(zoneId, measurementContains(bucketToPoint(bucket(day), within = cardBucketWindow(zone, now))!!.measured_at, shown))
        }
    }

    @Test fun dayTotalsAreDrawnByTheHourAndNeverAddedTogether() {
        val zone = java.time.ZoneId.of("Pacific/Auckland")
        val now = Instant.parse("2026-11-06T02:00:00Z") // 15:00 on 6 Nov
        val dates = listOf("2026-11-05", "2026-11-06").map { day ->
            Instant.parse(cardBucketPoint(bucket(day, "steps", unit = "steps"), true, zone, now)!!.measured_at).atZone(zone).toLocalDate().toString()
        }
        assertEquals(listOf("2026-11-05", "2026-11-06"), dates)
        // 20:00 on 5 Nov in New York: tomorrow's UTC bucket holds this evening.
        val ny = java.time.ZoneId.of("America/New_York")
        assertEquals("2026-11-05T17:00:00Z", cardBucketPoint(bucket("2026-11-06", "steps", unit = "steps"), true, ny, Instant.parse("2026-11-06T01:00:00Z"))!!.measured_at)
        // An old day keeps its own time.
        assertEquals("2024-06-05T12:00:00Z", cardBucketPoint(bucket("2024-06-05"), false, zone, now)!!.measured_at)
        val year = measurementFetchBounds(TimeRangeSel(preset = "1y"), zone, now)
        assertEquals(90, cardHourWindow(year, cumulative = true)?.calendarDays)
        assertNull(cardHourWindow(year, cumulative = false))
        assertEquals(14, cardHourWindow(measurementFetchBounds(TimeRangeSel(preset = "14d"), zone, now), cumulative = false)?.calendarDays)
    }

    @Test fun theIndexFallsBackWhereTheServerCannotGiveIt() = runBlocking {
        val service = api.service()
        api.on("$base/measurements/index", """{"detail":{"code":"security_store_unavailable"}}""", 503)
        api.on("$base/measurements", com.google.gson.Gson().toJson(listOf(newest)))
        assertEquals(MeasurementIndexOut(false, listOf(newest)), com.dossiermd.data.offline.liveMeasurementIndex(service, FAMILY_ID, "m"))
        // A server from before the index existed.
        api.on("$base/measurements/index", """{"detail":"Method Not Allowed"}""", 405)
        assertEquals(MeasurementIndexOut(false, listOf(newest)), com.dossiermd.data.offline.liveMeasurementIndex(service, FAMILY_ID, "m"))
        api.on("$base/measurements/index", """{"detail":{"code":"raw_window_too_large"}}""", 422)
        assertTrue(runCatching { com.dossiermd.data.offline.liveMeasurementIndex(service, FAMILY_ID, "m") }.exceptionOrNull()?.let(::isRawWindowRefusal) == true)
        // The person page cannot name the other series then, so it says the read failed.
        assertTrue(runCatching { read() }.exceptionOrNull()?.let(::isRawWindowRefusal) == true)
        api.on("$base/measurements/index", """{"detail":"busy"}""", 503)
        assertTrue(runCatching { com.dossiermd.data.offline.liveMeasurementIndex(service, FAMILY_ID, "m") }.isFailure)
    }
}
