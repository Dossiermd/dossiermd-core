package com.dossiermd

import com.dossiermd.data.CorrelationData
import com.dossiermd.data.SeriesPayload
import com.dossiermd.data.SeriesPoint
import com.dossiermd.data.SeriesRef
import com.dossiermd.ui.AxisExtent
import com.dossiermd.ui.ChartBand
import com.dossiermd.ui.Grain
import com.dossiermd.ui.axisExtent
import com.dossiermd.ui.axisTitle
import com.dossiermd.ui.correlationStatsLine
import com.dossiermd.ui.dayBasisLine
import com.dossiermd.ui.fitLine
import com.dossiermd.ui.gapThresholdMs
import com.dossiermd.ui.grainOf
import com.dossiermd.ui.hubInstantMs
import com.dossiermd.ui.overlayAxisTitle
import com.dossiermd.ui.overlayExtent
import com.dossiermd.ui.overlayLegendLabel
import com.dossiermd.ui.pointRuns
import com.dossiermd.ui.seriesPayloadBands
import com.dossiermd.ui.seriesPayloadPoints
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class HubChartsTest {
    private fun series(label: String, unit: String?, grain: String = "raw", axis: String = "left", points: List<SeriesPoint> = emptyList()) =
        SeriesPayload(ref = SeriesRef("measurement", label.lowercase()), label = label, unit = unit, axis = axis, grain = grain, points = points)

    @Test
    fun extents_include_bucket_bands_and_pad_a_flat_series() {
        val s = series("Glucose", "mmol/L", "day", points = listOf(SeriesPoint(t = "2026-09-01T12:00:00Z", v = 6.0, lo = 4.1, hi = 11.2)))
        assertEquals(AxisExtent(4.1, 11.2), overlayExtent(listOf(s)))
        // Flat series: pad = max(1, 5 % of |value|) each side.
        assertEquals(AxisExtent(76.0, 84.0), axisExtent(listOf(80.0, 80.0)))
        assertEquals(AxisExtent(-1.0, 1.0), axisExtent(listOf(0.0)))
        assertNull(axisExtent(emptyList()))
    }

    @Test
    fun axis_titles_name_one_series_or_a_shared_unit() {
        assertEquals("Weight (kg)", overlayAxisTitle(listOf(series("Weight", "kg"))))
        assertEquals("mmHg", overlayAxisTitle(listOf(series("Systolic", "mmHg"), series("Diastolic", "mmHg"))))
        assertEquals("Steps · Mood", overlayAxisTitle(listOf(series("Steps", "steps"), series("Mood", null))))
        assertEquals("Mood", axisTitle("Mood", null))
        assertEquals("Sleep (h)", axisTitle("Sleep", "h"))
    }

    @Test
    fun the_legend_says_which_axis_and_grain() {
        assertEquals("Weight", overlayLegendLabel(series("Weight", "kg")))
        assertEquals(
            "Glucose (right axis) — hourly mean, shaded hourly range",
            overlayLegendLabel(series("Glucose", "mmol/L", "hour", "right")),
        )
    }

    @Test
    fun lines_break_across_gaps_in_bucketed_series_only() {
        val pts = listOf("2026-09-01", "2026-09-02", "2026-09-05", "2026-09-06").map { SeriesPoint(t = "${it}T12:00:00Z", v = 1.0) } +
            SeriesPoint(t = "2026-09-07T12:00:00Z", v = null)
        assertEquals(listOf(2, 2), pointRuns(pts, gapThresholdMs("day")).map { it.size })
        assertEquals(listOf(4), pointRuns(pts, gapThresholdMs("raw")).map { it.size })
        assertEquals(90 * 60_000L, gapThresholdMs("hour"))
    }

    @Test
    fun correlation_lines_state_r_ci_n_and_day_basis() {
        val c = CorrelationData(
            x_label = "Sleep", y_label = "Mood", n = 38, r = 0.4234, ci_low = 0.1167, ci_high = 0.6561,
            likely_chance = false, strength = "moderate", direction = "positive", slope = 0.5, intercept = 1.0,
            day_basis = "local", lag_days = 1,
        )
        assertEquals("r = 0.42 (95% CI 0.12 to 0.66) · 38 days", correlationStatsLine(c))
        // Half away from zero, as tileDescription rounds.
        assertEquals("r = -0.43 · 1 day", correlationStatsLine(c.copy(r = -0.425, ci_low = null, n = 1)))
        assertEquals("Days are counted in your time zone.", dayBasisLine("local"))
        assertEquals("Days are counted in UTC.", dayBasisLine("utc"))
        assertEquals((2.0 to 2.0) to (6.0 to 4.0), fitLine(c, 2.0, 6.0))
        assertNull(fitLine(c.copy(slope = null), 2.0, 6.0))
    }

    @Test
    fun a_server_series_becomes_the_shared_charts_input() {
        val s = SeriesPayload(
            ref = SeriesRef("measurement", "other:energy"),
            label = "Energy",
            unit = null,
            grain = "day",
            points = listOf(
                SeriesPoint(t = "2026-09-01T12:00:00Z", v = 6.0, lo = 4.0, hi = 8.0),
                SeriesPoint(t = "2026-09-02T12:00:00Z", v = null),
            ),
        )
        val pts = seriesPayloadPoints(s, "m1")
        assertEquals(1, pts.size)
        assertEquals("other", pts[0].metric_type)
        assertEquals("energy", pts[0].custom_metric)
        assertEquals(6.0, pts[0].value, 0.0)
        assertEquals(listOf(ChartBand(hubInstantMs("2026-09-01T12:00:00Z"), 4.0, 8.0)), seriesPayloadBands(s))
        assertEquals(Grain.DAY, grainOf("day"))
        assertEquals(Grain.RAW, grainOf("raw"))
        val bp = seriesPayloadPoints(
            SeriesPayload(ref = SeriesRef("measurement", "blood_pressure"), label = "BP", unit = "mmHg", grain = "raw",
                points = listOf(SeriesPoint(t = "2026-09-01T08:00:00Z", v = 120.0, v2 = 80.0))),
            "m1",
        ).single()
        assertEquals("blood_pressure", bp.metric_type)
        assertEquals(80.0, bp.value2!!, 0.0)
    }
    @Test
    fun explicit_missing_values_break_a_trace_even_inside_the_grain_gap_limit() {
        val points = (0..2).map { hour ->
            SeriesPoint(t = "2026-09-01T0${hour}:00:00Z", v = if (hour == 1) null else 2.0)
        }
        assertEquals(listOf(1, 1), pointRuns(points, Long.MAX_VALUE).map { it.size })
    }
    @Test
    fun the_second_value_has_its_own_trace_gaps_and_named_line_style() {
        val points = (0..2).map { hour ->
            SeriesPoint(t = "2026-09-01T0${hour}:00:00Z", v = 120.0, v2 = if (hour == 1) null else 80.0)
        }
        assertEquals(listOf(1, 1), pointRuns(points, Long.MAX_VALUE, secondary = true).map { it.size })
        assertEquals(listOf(80.0, 80.0), pointRuns(points, Long.MAX_VALUE, secondary = true).flatten().map { it.v })
        val bp = series("Blood pressure", "mmHg", points = points).copy(ref = SeriesRef("measurement", "blood_pressure"))
        assertEquals("Blood pressure — systolic (solid), diastolic (dashed)", overlayLegendLabel(bp))
        assertEquals(AxisExtent(80.0, 120.0), overlayExtent(listOf(bp)))
    }

}
