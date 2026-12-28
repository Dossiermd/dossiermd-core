package com.dossiermd.ui

import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MetricRangeOut
import java.time.LocalDate
import java.time.ZoneId
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TrendMetricRowsTest {
    private val today = LocalDate.of(2026, 9, 29)
    private fun bucket(metric: String, day: String, mean: Double, last: Double = mean, total: Double = mean,
        custom: String? = null, v2: Double? = null, unit: String? = null) = MeasurementDailyOut(
        member_id = "mem-1", metric_type = metric, custom_metric = custom, day = day, mean = mean, last = last,
        total = total, value2_last = v2, unit = unit,
    )
    private fun reading(metric: String, at: String, value: Double, v2: Double? = null, custom: String? = null) =
        canonicalReadingFixture(MeasurementOut(id = at, member_id = "mem-1", metric_type = metric, measured_at = at, value = value, value2 = v2, custom_metric = custom, unit = null))

    @Test fun bloodPressureShowsThePairAndABandVerdict() {
        // The verdict reads the series' delivered policy (here the general BP reference).
        val general = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0)
        val anchor = reading("blood_pressure", "2026-09-29T07:00:00Z", 142.0, 88.0)
        val rows = trendMetricRowsFromBuckets(
            listOf(bucket("blood_pressure", "2026-09-28", 130.0, v2 = 84.0, unit = "mmHg"),
                bucket("blood_pressure", "2026-09-29", 141.0, last = 142.0, v2 = 88.0, unit = "mmHg")),
            ranges = emptyList(), today = today, policyFor = { _, _, _ -> testPolicyFor(general, anchor) },
        )
        val bp = rows.single()
        assertEquals("142/88", bp.value)
        assertEquals("mmHg", bp.unit)
        assertEquals("Latest today", bp.statusText)
        assertEquals("Above your range", bp.tag)
        assertEquals(listOf(130.0, 141.0), bp.points)
        // Without a delivered policy: no tag, no sampled trend words.
        val bare = trendMetricRowsFromBuckets(
            listOf(bucket("blood_pressure", "2026-09-29", 141.0, last = 142.0, v2 = 88.0, unit = "mmHg")),
            ranges = emptyList(), today = today,
        ).single()
        assertNull(bare.tag)
        assertEquals("Latest today", bare.statusText)
    }

    @Test fun cumulativeMetricsUseDayTotals() {
        val steps = trendMetricRowsFromBuckets(
            listOf(bucket("steps", "2026-09-28", 400.0, total = 8210.0), bucket("steps", "2026-09-29", 300.0, total = 3904.0)),
            emptyList(), today,
        ).single()
        assertEquals(fmtFigure(3904.0), steps.value)
        assertEquals(listOf(8210.0, 3904.0), steps.points)
        assertNull(steps.tag)
    }

    @Test fun aLegacyCustomSeriesJoinsItsFirstClassMetric() {
        val rows = trendMetricRowsFromBuckets(
            listOf(bucket("other", "2026-09-28", 63.0, custom = "resting_heart_rate"),
                bucket("resting_heart_rate", "2026-09-29", 64.0)),
            emptyList(), today,
        )
        assertEquals(listOf("resting_heart_rate"), rows.map { it.key })
    }

    @Test fun favouritesArePinned() {
        val favourite = MetricRangeOut(id = "r1", member_id = "mem-1", metric_type = "weight", favorite = true)
        val rows = trendMetricRowsFromBuckets(listOf(bucket("weight", "2026-09-29", 84.6)), listOf(favourite), today)
        assertTrue(rows.single().pinned)
    }

    @Test fun readingsFallbackUsesTheNewestReadingAndLocalDays() {
        val london = ZoneId.of("Europe/London")
        val rows = trendMetricRowsFromReadings(
            listOf(reading("weight", "2026-09-27T07:00:00Z", 85.0), reading("weight", "2026-09-29T07:00:00Z", 84.6),
                reading("steps", "2026-09-28T23:30:00Z", 500.0), reading("steps", "2026-09-29T12:00:00Z", 3404.0)),
            emptyList(), today, london,
        )
        assertEquals("84.6", rows.first { it.key == "weight" }.value)
        // 23:30Z on the 28th is 00:30 BST on the 29th: both steps readings are today's.
        assertEquals(fmtFigure(3904.0), rows.first { it.key == "steps" }.value)
    }

    @Test fun readingsFallbackSortsByInstantNotRawString() {
        // Three offsets whose STRING order disagrees with true chronological (instant) order: A
        // "…T20:00+05:00" = 2026-09-27T15:00Z (earliest); C "2026-09-28T23:00:00Z" is truly the
        // LATEST reading, but its string sorts BEFORE B "2026-09-29T02:00:00+05:00" (=
        // 2026-09-28T21:00Z, actually the MIDDLE reading) purely because B's date prefix is "29".
        // A naive string sort of measured_at would pick B as "newest" and order the sparkline
        // [A, C, B] instead of the true [A, B, C].
        val rows = trendMetricRowsFromReadings(
            listOf(
                reading("weight", "2026-09-27T20:00:00+05:00", 60.0),
                reading("weight", "2026-09-29T02:00:00+05:00", 65.0),
                reading("weight", "2026-09-28T23:00:00Z", 70.0),
            ),
            emptyList(), today, ZoneId.of("UTC"),
        )
        val weight = rows.single()
        assertEquals(fmtFigure(70.0), weight.value)
        assertEquals(listOf(60.0, 65.0, 70.0), weight.points)
    }

    @Test fun orderIsClinicalPriorityThenRecency() {
        val rows = orderTrendMetricRows(trendMetricRowsFromBuckets(
            listOf(bucket("steps", "2026-09-29", 1.0), bucket("weight", "2026-09-20", 84.0),
                bucket("blood_pressure", "2026-09-10", 120.0, v2 = 80.0), bucket("hrv", "2026-09-28", 40.0)),
            emptyList(), today,
        ))
        assertEquals(listOf("blood_pressure", "weight", "steps", "hrv"), rows.map { it.key })
    }

    @Test fun mixedUnitsFallsBackOnlyForThatSeriesNotEveryMetric() {
        // one lb-among-kg weight series must not force a raw re-decrypt of every metric —
        // only the mixed series' own metric type falls back; a clean series keeps its bucket row.
        val api = FakeApi()
            .on(
                "families/$FAMILY_ID/measurements/daily",
                """{"coverage":{"complete":true,"rebuilding":false},"days":[
                    {"member_id":"mem-1","metric_type":"weight","day":"2026-09-29","grain":"day","count":2,"mean":84.0,"min":80.0,"max":88.0,"first":80.0,"last":88.0,"total":168.0,"unit":"kg","mixed_units":true},
                    {"member_id":"mem-1","metric_type":"blood_glucose","day":"2026-09-29","grain":"day","count":1,"mean":5.5,"min":5.5,"max":5.5,"first":5.5,"last":5.5,"total":5.5,"unit":"mmol/L"}
                ]}""",
            )
            .onQuery(
                "families/$FAMILY_ID/measurements",
                mapOf("metric_type" to "weight"),
                canonicalReadingsJson("""[{"id":"m1","member_id":"mem-1","metric_type":"weight","measured_at":"2026-09-29T07:00:00Z","value":84.6,"unit":"kg"}]"""),
            )
            .on("families/$FAMILY_ID/metric-ranges", "[]")
        try {
            val rows = kotlinx.coroutines.runBlocking { loadTrendMetricRows(api.repository(), FAMILY_ID, "mem-1", today) }
            assertEquals(setOf("weight", "blood_glucose"), rows.map { it.key }.toSet())
            // From the raw fallback (84.6), not the mixed bucket's own last (88.0).
            assertEquals(fmtFigure(84.6), rows.first { it.key == "weight" }.value)
            // Exactly one raw measurements read, scoped to the mixed series' own metric type —
            // never a fetch of every metric for one mislabelled weight.
            assertEquals(1, api.requestUrls.count { it.contains("/measurements?") })
            assertTrue(api.requestUrls.any { it.contains("metric_type=weight") })
        } finally { api.stop() }
    }

    @Test fun incompleteCoverageFallsBackToRawReadings() {
        val api = FakeApi()
            .on("families/$FAMILY_ID/measurements/daily", """{"coverage":{"complete":false,"rebuilding":true},"days":[]}""")
            .on("families/$FAMILY_ID/measurements", canonicalReadingsJson("""[{"id":"m1","member_id":"mem-1","metric_type":"weight","measured_at":"2026-09-29T07:00:00Z","value":84.6,"unit":"kg"}]"""))
            .on("families/$FAMILY_ID/metric-ranges", "[]")
        try {
            val rows = kotlinx.coroutines.runBlocking { loadTrendMetricRows(api.repository(), FAMILY_ID, "mem-1", today) }
            assertEquals(listOf("weight"), rows.map { it.key })
            assertTrue(api.requests.contains("GET families/$FAMILY_ID/measurements"))
        } finally { api.stop() }
    }

    @Test fun nullableBucketShowsUnavailableAndItsExclusions() {
        val missing = bucket("weight", "2026-09-29", 80.0).copy(
            count=0, n_total=1, excluded_unconvertible=1, mean=null, min=null, max=null,
            first=null, last=null, total=null, unavailable_reason="no_convertible_values",
        )
        val row = trendMetricRowsFromBuckets(listOf(bucket("weight", "2026-09-28", 80.0), missing), emptyList(), today).single()
        assertEquals("Unavailable", row.value)
        assertTrue(row.points.isEmpty())
        assertTrue(row.statusText.contains("1 excluded from calculations"))
    }
    @Test fun bucketRowsPartitionStoredCustomUnitsAndLabelEachScale() {
        val rows=trendMetricRowsFromBuckets(listOf(
            bucket("other","2026-09-28",500.0,custom="hydration",unit="ml"),
            bucket("other","2026-09-29",0.5,custom="hydration",unit="l"),
            bucket("other","2026-09-29",2.0,custom="hydration",unit=null),
        ),emptyList(),today)
        assertEquals(3,rows.size)
        assertEquals(listOf("ml","l",null),rows.map { it.unit })
        assertEquals(listOf(listOf(500.0),listOf(0.5),listOf(2.0)),rows.map { it.points })
        assertEquals(listOf("Hydration (ml)","Hydration (l)","Hydration (no unit)"),rows.map { it.label })
        assertTrue(rows.all { it.key == "other:hydration" })
    }

    @Test fun excludedNewestOriginalCannotResurfaceAnEligibleBucketLast() {
        val last=bucket("blood_pressure","2026-09-29",120.0,v2=75.0,unit="mmHg").copy(
            count=1,n_total=2,excluded_unconvertible=1,unavailable_reason=null)
        val row=trendMetricRowsFromBuckets(listOf(last),emptyList(),today).single()
        assertEquals("Unavailable",row.value)
        assertTrue(row.points.isEmpty())
        assertNull(row.tag)
        assertTrue(row.statusText.contains("1 excluded from calculations"))
        val older=last.copy(day="2026-09-28")
        assertEquals("120/75",trendMetricRowsFromBuckets(listOf(older,last.copy(excluded_unconvertible=0,n_total=1)),emptyList(),today).single().value)
    }

    @Test fun aPartOfADayIsNotAPointOnADailyTotalsLine() {
        val days = listOf("2026-09-26" to 8000.0, "2026-09-27" to 9000.0, "2026-09-28" to 40.0)
            .map { (day, total) -> bucket("steps", day, total, unit = "steps").copy(total = total) }
        val summary = SummaryState.Ready(com.dossiermd.data.SeriesSummaryOut(metric_type = "steps", unit = "steps", n = 3,
            daily_totals = com.dossiermd.data.DailyTotalsSummaryOut(days_logged = 3, total = 17_040.0, mean = 5680.0, min = 40.0, max = 9000.0, first = 8000.0, last = 9000.0)))
        assertEquals(listOf(8000.0, 9000.0), trendMetricRowsFromBuckets(days, emptyList(), today, partialDays = setOf("2026-09-28")) { _, _, _ -> summary }.single().points)
        assertEquals(listOf(8000.0, 9000.0, 40.0), trendMetricRowsFromBuckets(days, emptyList(), today).single().points)
    }

    /** A trends load for an account in [zone]: weight every UTC day, one edge reading, and its own summaries. */
    private fun trendsLoad(zone: String, api: FakeApi): List<TrendMetricRow> {
        val saved = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = zone
            api.on("families/$FAMILY_ID/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false},"days":[
                    {"member_id":"mem-1","metric_type":"weight","day":"2026-09-27","grain":"day","count":1,"mean":85.0,"min":85.0,"max":85.0,"first":85.0,"last":85.0,"total":85.0,"unit":"kg"},
                    {"member_id":"mem-1","metric_type":"steps","day":"2026-09-27","grain":"day","count":1,"mean":4000.0,"min":4000.0,"max":4000.0,"first":4000.0,"last":4000.0,"total":4000.0,"unit":"steps"}
                ]}""")
                .on("families/$FAMILY_ID/metric-ranges", "[]")
                .onSummaryRead(FAMILY_ID) { url ->
                    // An edge is one part of a day; the label summary is the whole 90 days.
                    val edge = java.time.Duration.between(java.time.Instant.parse(url.queryParameter("start")), java.time.Instant.parse(url.queryParameter("end"))).toDays() < 2
                    com.dossiermd.data.SeriesSummaryOut(metric_type = "weight", unit = "kg", complete = true, policy_version = 1, canonical_version = 1,
                        n = if (edge) 1 else 3, n_total = if (edge) 1 else 3, mean = 84.0, min = 84.0, max = 84.0, first = 84.0, last = 84.0,
                        latest = com.dossiermd.data.LatestReadingOut("r1", "2026-09-28T22:30:00Z", 84.6))
                }
            return kotlinx.coroutines.runBlocking { loadTrendMetricRows(api.repository(), FAMILY_ID, "mem-1", today) }
        } finally {
            DateFormatPrefs.timeZone = saved
            api.stop()
        }
    }

    private fun edgeReads(api: FakeApi) = api.requestUrls.map { it.toHttpUrl() }.filter { it.encodedPath.endsWith("/measurements/summary") }
        .map { it.queryParameter("start")!! to it.queryParameter("end")!! }.filter { (s, e) -> java.time.Duration.between(java.time.Instant.parse(s), java.time.Instant.parse(e)).toDays() < 2 }

    @Test fun everyZoneReadsWholeDaysAndAtMostTwoEdgesNeverTheReadings() {
        // London in summer (UTC+1), Kathmandu (UTC+5:45) and UTC: no account re-reads 90 days of readings.
        for ((zone, start) in listOf("Europe/London" to "2026-07-01T23:00:00Z", "Asia/Kathmandu" to "2026-07-01T18:15:00Z", "UTC" to null)) {
            val api = FakeApi()
            val rows = trendsLoad(zone, api)
            assertEquals(zone, 0, api.requests.count { it.endsWith("/measurements") })
            assertEquals(zone, 1, api.requests.count { it.endsWith("/measurements/daily") })
            val edges = edgeReads(api)
            assertTrue("$zone $edges", if (start == null) edges.isEmpty() else edges.size in 1..2 && edges.any { it.first == start })
            // The newest reading and its own account day are the summary's.
            val weight = rows.first { it.key == "weight" }
            assertEquals(zone, "84.6", weight.value)
            assertEquals(zone, if (zone == "UTC") "Latest yesterday" else if (zone == "Asia/Kathmandu") "Latest today" else "Latest yesterday", weight.statusText)
            // A UTC bucket is not a day of steps for an account outside UTC: without its summary there is no total to show.
            assertEquals(zone, if (zone == "UTC") fmtFigure(4000.0) else "Unavailable", rows.first { it.key == "steps" }.value)
        }
    }

}
