package com.dossiermd.ui

import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MetricRangeOut
import java.time.LocalDate
import java.time.ZoneId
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

}
