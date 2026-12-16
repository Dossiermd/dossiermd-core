package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The sentence above the metric screen's figure: each branch, and the no-read case. */
class MeasurementHeadlineTest {
    private fun r(v: Double, at: String, v2: Double? = null, metric: String = "weight", unit: String? = null) =
        MeasurementOut(id = at, member_id = "m", metric_type = metric,
            unit = unit ?: if (metric == "blood_pressure") "mmHg" else null, measured_at = at, value = v, value2 = v2)

    /** The delivered band (drawable edges) and whether the server applied a personal target. */
    private val band = DrawableBand(60.0, 80.0)
    private val none = DrawableBand()

    @Test fun nothingToSayWithoutReadings() = assertNull(measurementHeadline("weight", null, emptyList(), band, true))

    @Test fun majorityVerdictAgainstTheBand() {
        val above = (1..6).map { r(90.0, "2026-09-0${it}T07:00:00Z") } + (7..9).map { r(70.0, "2026-09-0${it}T07:00:00Z") }
        assertEquals("Above your range on 6 of the last 9 readings", measurementHeadline("weight", null, above, band, true))
        val within = (1..5).map { r(70.0, "2026-09-0${it}T07:00:00Z") }
        assertEquals("Within your range on 5 of the last 5 readings", measurementHeadline("weight", null, within, band, true))
        val below = (1..4).map { r(50.0, "2026-09-0${it}T07:00:00Z") } + r(70.0, "2026-09-05T07:00:00Z")
        assertEquals("Below your range on 4 of the last 5 readings", measurementHeadline("weight", null, below, band, true))
    }

    /** "Within" only when within IS the majority: 7 of 10 out of range never opens "Within". */
    @Test fun noMajorityIsSaidAsOutsideTheRange() {
        val swings = (1..4).map { r(90.0, "2026-09-0${it}T07:00:00Z") } +
            (5..7).map { r(50.0, "2026-09-0${it}T07:00:00Z") } +
            listOf(8, 9).map { r(70.0, "2026-09-0${it}T07:00:00Z") } + r(70.0, "2026-09-10T07:00:00Z")
        assertEquals("Outside your range on 7 of the last 10 readings",
            measurementHeadline("weight", null, swings, band, true))
    }

    /** The chart on the same card calls a built-in band "typical range"; the sentence must agree. */
    @Test fun aBuiltInBandIsTheTypicalRangeNotYours() {
        val within = (1..3).map { r(70.0, "2026-09-0${it}T07:00:00Z", metric = "heart_rate") }
        assertEquals("Within the typical range on 3 of the last 3 readings",
            measurementHeadline("heart_rate", null, within, band, false))
        assertEquals("Within your range on 3 of the last 3 readings",
            measurementHeadline("heart_rate", null, within, band, true))
    }

    /** One or two readings are not a majority of anything: no "1 of the last 1 readings". */
    @Test fun aBandVerdictNeedsThreeReadings() {
        val two = (1..2).map { r(70.0, "2026-09-0${it}T07:00:00Z") }
        assertNull(measurementHeadline("weight", null, two.take(1), band, true))
        assertNull(measurementHeadline("weight", null, two, band, true))
    }

    /** A band holds in ONE unit; kg judged against a band in lb would state a false verdict. */
    @Test fun mixedUnitsSayNothing() {
        val mixed = (1..3).map { r(80.0, "2026-09-0${it}T07:00:00Z", unit = "kg") } +
            (4..6).map { r(176.0, "2026-09-0${it}T07:00:00Z", unit = "lb") }
        assertNull(measurementHeadline("weight", null, mixed, band, true))
        assertNull(measurementHeadline("weight", null, mixed, none, false))
    }

    /** No delivered band → no sentence, never a sampled Rising/Falling/Steady. */
    @Test fun noSentenceWithoutADeliveredBand() {
        val rising = (1..6).map { r(it * 10.0, "2026-09-0${it}T07:00:00Z") }
        assertNull(measurementHeadline("hrv", null, rising, none, false))
    }

    /**
     * No blood-pressure headline on this branch: the status tag beside it judges systolic alone, so a band
     * sentence would say "Within your range" over a diastolic of 95, and the home signal's clinical category
     * contradicted the person's own target ("stage 1 hypertension" beside "In band"). It returns with the
     * pair-aware verdict.
     */
    @Test fun bloodPressureHasNoHeadlineYet() {
        val pairs = (1..4).map { r(142.0, "2026-09-0${it}T07:00:00Z", v2 = 88.0, metric = "blood_pressure") }
        val bp = DrawableBand(110.0, 135.0, null, 70.0, 85.0)
        assertNull(measurementHeadline("blood_pressure", null, pairs, bp, true))
        assertNull(measurementHeadline("blood_pressure", null, pairs, bp, false))
    }

    /** Steps arrive as partial tallies of a day: a per-reading verdict or trend would describe no day. */
    @Test fun aCumulativeSeriesHasNoReadingLevelHeadline() {
        val steps = (1..6).map { r(it * 1000.0, "2026-09-0${it}T07:00:00Z", metric = "steps") }
        assertNull(measurementHeadline("steps", null, steps, DrawableBand(6000.0, 12000.0), false))
        assertNull(measurementHeadline("steps", null, steps, none, false))
    }

    @Test fun theLogActionKeepsAnAcronymsCapitals() {
        assertEquals("Log blood pressure", measurementLogLabel("Blood pressure"))
        assertEquals("Log BMI", measurementLogLabel("BMI"))
        assertEquals("Log HRV (RMSSD)", measurementLogLabel("HRV (RMSSD)"))
        assertEquals("Log VO₂ max", measurementLogLabel("VO₂ max"))
        assertEquals("Log ketones", measurementLogLabel("Ketones"))
    }

    /** The hero chart's Y axis is metric-aware ("Blood pressure (mmHg)"), not the chart's
     *  own series-unit fallback — the binding axis-label convention. */
    @Test fun chartYLabelNamesTheMetricAndItsUnit() {
        assertEquals("Blood pressure (mmHg)", measurementChartYLabel("Blood pressure", "mmHg"))
        assertEquals("Steps", measurementChartYLabel("Steps", null))
    }

    /** Readings carry mixed UTC offsets, so "last" is by instant — the raw string sorts them wrong. */
    @Test fun lastMeansLatestInstantNotLatestString() {
        // By instant: 10 → 20 → 30, rising. By string: "…T00:00-10:00" < "…T05:00Z" < "…T10:00+10:00",
        // which reads 30 → 20 → 10 and would say "Falling".
        val mixed = listOf(
            r(10.0, "2026-09-06T10:00:00+10:00"), // 2026-09-06T00:00Z
            r(20.0, "2026-09-06T05:00:00Z"),
            r(30.0, "2026-09-06T00:00:00-10:00"), // 2026-09-06T10:00Z
        )
        // The three readings judged against a delivered 0–15 band: two are above it.
        assertEquals("Above your range on 2 of the last 3 readings",
            measurementHeadline("hrv", null, mixed, DrawableBand(0.0, 15.0), true))

        // The oldest reading, written with +14:00, sorts second as a string — into the last ten.
        val inRange = (1..9).map { r(70.0, "2026-09-0${it}T07:00:00Z") } + r(70.0, "2026-09-10T07:00:00Z")
        val oldAbove = r(90.0, "2026-09-01T10:00:00+14:00") // 2026-08-31T20:00Z
        assertEquals("Within your range on 10 of the last 10 readings",
            measurementHeadline("weight", null, inRange + oldAbove, band, true))
    }

    /** The shared order every list on the screen uses: by instant, oldest first, each parsed once. */
    @Test fun readingsSortByInstant() {
        val a = r(1.0, "2026-09-08T09:00:00+05:00") // 04:00Z
        val b = r(2.0, "2026-09-08T06:00:00Z")
        val c = r(3.0, "2026-09-08T01:00:00-04:00") // 05:00Z
        assertEquals(listOf(a, c, b), listOf(b, a, c).sortedByInstant())
    }
}
