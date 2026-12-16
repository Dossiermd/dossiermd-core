package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.SeriesSummaryOut
import com.google.gson.Gson
import com.google.gson.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.ZoneId
import java.time.temporal.ChronoUnit

// TWIN: web lib/measurementSummary.test.ts ↔ iOS MeasurementSummaryTests.swift (same vectors).
class MeasurementSummaryTest {
    private val gson = Gson()
    private val root = generateSequence(File(".").absoluteFile) { it.parentFile }
        .first { File(it, "tests/fixtures/measurement_summary_contract_v1.json").isFile }
    private val wire = gson.fromJson(File(root, "tests/fixtures/measurement_summary_contract_v1.json").readText(), JsonObject::class.java)
    private val policy = gson.fromJson(File(root, "tests/fixtures/measurement_summary_policy_v1.json").readText(), JsonObject::class.java)

    private fun summaryCase(name: String): SeriesSummaryOut {
        val (group, key) = when {
            name.startsWith("condition:") -> "condition_summaries" to name.removePrefix("condition:")
            name.startsWith("accepted:") -> "accepted_condition_summaries" to name.removePrefix("accepted:")
            else -> "cases" to name
        }
        val json = wire.getAsJsonObject(group).getAsJsonObject(key) ?: error("Unknown summary case: $name")
        return gson.fromJson(json, SeriesSummaryOut::class.java)
    }

    private fun windowFor(s: SeriesSummaryOut): MeasurementWindow {
        val zone = ZoneId.of(s.tz)
        val start = summaryInstant(s.window_start)!!
        val end = summaryInstant(s.window_end_exclusive)!!
        val startDate = start.atZone(zone).toLocalDate()
        val endDate = end.minusNanos(1).atZone(zone).toLocalDate()
        return MeasurementWindow(s.window_start!!, s.window_end_exclusive!!, s.tz, startDate.toString(), endDate.toString(),
            (ChronoUnit.DAYS.between(startDate, endDate) + 1).toInt(), start, end)
    }

    private fun scopeFor(s: SeriesSummaryOut, histBins: Int = 12, agpSlots: Int = if (s.metric_type == "blood_glucose") 48 else 0) =
        SummaryScope(s.member_id!!, s.metric_type, s.custom_metric, s.unit, windowFor(s), histBins, agpSlots)

    private fun ready(name: String): SummaryState = summaryCase(name).let { summaryForScope(it, scopeFor(it)) }

    private fun clinicalRows(memberId: String = summaryCase("complete").member_id!!): List<MeasurementOut> {
        val readings = gson.fromJson(File(root, "tests/fixtures/clinical_correctness.json").readText(), JsonObject::class.java)
            .getAsJsonArray("readings")
        return readings.mapIndexed { i, el ->
            val r = el.asJsonObject
            MeasurementOut(
                id = "clinical-${i + 1}", member_id = memberId, metric_type = "blood_glucose",
                unit = r["unit"].asString,
                measured_at = summaryInstant(r["measured_at"].asString)!!.toString(),
                value = r["value"].asDouble,
                canonical_value = r["expected_canonical_value"].asDouble, canonical_unit = "mmol/L",
                canonical_status = "ready", canonical_version = 1,
            )
        }
    }

    @Test fun rejectsAnotherWindowAndKeepsPrimaryPolicyUnderADisplaySwitch() {
        val s = summaryCase("complete")
        val scope = scopeFor(s)
        assertTrue(summaryForScope(s, scope) is SummaryState.Ready)
        assertTrue(summaryForScope(s.copy(complete = false), scope) is SummaryState.Unavailable)
        assertTrue(summaryForScope(s.copy(member_id = "another-person"), scope) is SummaryState.Unavailable)
        assertTrue(summaryForScope(s.copy(policy_version = 99), scope) is SummaryState.Unsupported)
        assertTrue(summaryForScope(s.copy(policy_version = null), scope) is SummaryState.Unavailable)
        assertTrue(summaryForScope(s.copy(window_end_exclusive = "2026-10-16T22:00:00Z"), scope) is SummaryState.Unavailable)
        assertTrue(summaryForScope(s.copy(tz = "UTC"), scope) is SummaryState.Unavailable)
        assertTrue(summaryForScope(s.copy(start = "2026-10-03T00:00:00Z"), scope) is SummaryState.Ready)
        val shown = summaryForDisplay(s, "mg/dL")!!
        assertEquals(136.577956, shown.mean!!, 1e-6)
        assertEquals(75.0, shown.percentages!!.within, 0.0)
        assertEquals(6.57694470752, shown.glucose_estimates!!.gmi_percent!!, 1e-10)
        assertEquals(180.182, shown.resolved_range!!.high!!, 1e-6)
        assertEquals(216.2184, shown.latest!!.value, 1e-6)
        assertEquals(s.resolved_range!!.states, shown.resolved_range!!.states)
        assertEquals(7.58, s.mean!!, 0.0)
        assertSame(s, summaryForDisplay(s, "mmol/L"))
    }

    @Test fun projectsBandEdgesUrgencyAndDailyTotalDistributionsIntoTheDisplayUnit() {
        val s = summaryCase("complete")
        val shown = summaryForDisplay(s, "mg/dL")!!
        assertEquals(listOf("below", "within", "above"), shown.bands.map { it.key })
        assertEquals(listOf("mg/dL", "mg/dL", "mg/dL"), shown.bands.map { it.unit })
        assertNull(shown.bands[0].lo)
        assertEquals(70.27098, shown.bands[0].hi!!, 1e-5)
        assertEquals(70.27098, shown.bands[1].lo!!, 1e-5)
        assertEquals(180.182, shown.bands[1].hi!!, 1e-5)
        assertEquals(180.182, shown.bands[2].lo!!, 1e-5)
        assertNull(shown.bands[2].hi)
        assertEquals(listOf(0, 4, 1), shown.bands.map { it.count })
        assertEquals(listOf(0.0, 2700.0, 900.0), shown.bands.map { it.seconds })
        assertEquals(listOf(false, true, false), shown.bands.map { it.lo_inclusive })
        val urgent = summaryForDisplay(summaryCase("sparse_urgent"), "mg/dL")!!
        assertEquals(2.999 * 18.0182, urgent.urgency!!.value!!, 1e-6)
        assertEquals("glucose_very_low", urgent.urgency!!.trigger)
        val totals = summaryForDisplay(s.copy(daily_totals = summaryCase("cumulative_uneven").daily_totals), "mg/dL")!!.daily_totals!!
        assertEquals(90.091, totals.histogram[0].lo, 1e-6)
        assertEquals(180.182, totals.histogram[0].hi, 1e-6)
        assertEquals(1, totals.histogram[0].count)
        assertEquals(540.546, totals.by_weekday[3].mean, 1e-6)
        assertEquals(3.9, s.bands[1].lo!!, 0.0)
    }

    @Test fun methodLabelsAndCopyMatchTheSharedFixture() {
        val copy = policy.getAsJsonObject("copy")
        assertEquals(copy["time_weighted"].asString, summaryMethodLabel("time_weighted_linear_gap_capped_30m"))
        assertEquals(copy["per_reading"].asString, summaryMethodLabel("per_reading"))
        assertEquals(copy["per_account_day"].asString, summaryMethodLabel("per_account_day"))
        assertNull(summaryMethodLabel("unavailable"))
        assertEquals(copy["sparse"].asString, SUMMARY_SPARSE)
        assertEquals(copy["estimate"].asString, SUMMARY_ESTIMATE)
    }

    @Test fun keepsEachReadingLabelAgainstTheDeliveredConditionTarget() {
        val s = summaryCase("complete")
        val state = summaryForScope(s, scopeFor(s))
        assertEquals(listOf("normal", "normal", "normal", "normal", "high"), clinicalRows().map { readingStatus(it, state) })
        assertEquals(listOf("low", "normal", "normal", "high", "high"), clinicalRows().map { readingStatus(it, ready("reading_policy_personal")) })
        val day = summaryCase("reading_policy_day").let { summaryForScope(it, scopeFor(it, 12, 0)) }
        assertEquals(listOf("normal", "normal", "normal", "normal", "high"), clinicalRows().map { readingStatus(it, day) })
        assertNull(readingStatus(clinicalRows()[0].copy(measured_at = "2026-10-15T08:00:00Z"), day))
        assertNull(readingStatus(clinicalRows()[0].copy(canonical_status = "unconvertible", canonical_value = null), state))
        assertNull(readingStatus(clinicalRows()[0].copy(member_id = "someone-else"), state))
        assertNull(readingStatus(clinicalRows()[0], SummaryState.Unavailable()))
        // A cumulative series: the band is a per-day total, never one logged amount.
        val water = summaryCase("cumulative_uneven")
        val waterRow = clinicalRows(water.member_id!!)[0].copy(metric_type = "other", custom_metric = "Water intake", unit = "L",
            value = 15.0, canonical_value = 15.0, canonical_unit = "L", measured_at = "2026-10-10T12:00:00Z")
        assertNull(readingStatus(waterRow, ready("cumulative_uneven")))
        assertNull(readingStatus(clinicalRows()[0], summaryForScope(s.copy(daily_totals = water.daily_totals), scopeFor(s))))
        val edge = summaryCase("unavailable_personal_edge")
        val edgeRows = clinicalRows(edge.member_id!!).map { it.copy(measured_at = "2026-10-16T12:00:00Z") }
        assertEquals(List(5) { null }, edgeRows.map { readingStatus(it, summaryForScope(edge, scopeFor(edge))) })
    }

    @Test fun classifiesBpLikeThePythonPolicy() {
        val bp = summaryCase("bp_components").resolved_range!!
        assertEquals("high", classifyRange(110.0, 95.0, bp))
        assertEquals("high", classifyRange(85.0, 95.0, bp))
        assertEquals("low", classifyRange(85.0, 70.0, bp))
        assertEquals("normal", classifyRange(110.0, 70.0, bp))
        assertNull(classifyRange(110.0, null, bp))
        assertEquals("high", classifyRange(130.0, null, bp))
        assertEquals("normal", classifyRange(90.0, 80.0, bp))
        val base = summaryCase("complete").resolved_range!!
        // One edge only never says "within" (was "normal" while a blank side silently meant open).
        assertNull(classifyRange(99.0, null, base.copy(high = null, states = base.states.copy(high = "absent"))))
        assertNull(classifyRange(5.0, null, base.copy(low = null, states = base.states.copy(low = "unavailable"))))
        assertNull(classifyRange(5.0, null, base.copy(low = 8.0, high = 6.0)))
    }

    // (user-owned ranges), twin of Python `classify_component` / `classify_range(..., paired=True)`:
    // "normal" needs BOTH personal edges; one edge reports only the outside direction.
    @Test fun oneSidedBandNeverSaysWithin() {
        val both = summaryCase("complete").resolved_range!!
        val lowOnly = both.copy(high = null, states = both.states.copy(high = "absent"))
        val highOnly = both.copy(low = null, states = both.states.copy(low = "absent"))
        assertNull(classifyComponent(99.0, lowOnly, "value"))
        assertEquals("low", classifyComponent(both.low!! - 0.1, lowOnly, "value"))
        assertNull(classifyComponent(0.1, highOnly, "value"))
        assertEquals("high", classifyComponent(both.high!! + 0.1, highOnly, "value"))
        assertEquals("normal", classifyComponent((both.low + both.high!!) / 2, both, "value"))
        assertFalse(componentBandComplete(lowOnly, "value"))
        assertFalse(componentBandComplete(highOnly, "value"))
        assertTrue(componentBandComplete(both, "value"))
        // The fixture's own one-sided case: a personal high of 10.0 only.
        val fixtureHighOnly = summaryCase("glucose_high_only").resolved_range!!
        assertFalse(componentBandComplete(fixtureHighOnly, "value"))
        assertNull(classifyRange(5.0, null, fixtureHighOnly))
        assertEquals("high", classifyRange(10.1, null, fixtureHighOnly))
        // A suggestion is never a band: nothing personal, nothing to judge against.
        for (name in listOf("glucose_suggested_only", "glucose_condition_suggested_only", "bp_suggested_only", "condition:general")) {
            val none = summaryCase(name).resolved_range!!
            assertNull(name, classifyRange(5.0, null, none))
            assertNull(name, classifyRange(150.0, 95.0, none, paired = true))
        }
    }

    @Test fun pairedBloodPressureNeedsBothPairs() {
        val bp = summaryCase("bp_components").resolved_range!!
        val sysOnly = bp.copy(value2_low = null, value2_high = null,
            states = bp.states.copy(value2_low = "absent", value2_high = "absent"))
        // Inferred pairing (the old rule) would call this normal on the systolic band alone.
        assertEquals("normal", classifyRange(110.0, 70.0, sysOnly))
        assertNull(classifyRange(110.0, 70.0, sysOnly, paired = true))
        assertEquals("high", classifyRange(130.0, 70.0, sysOnly, paired = true))
        assertEquals("low", classifyRange(85.0, 70.0, sysOnly, paired = true))
        assertNull(bpBandStatus(110.0, 70.0, sysOnly))
        assertEquals("high", bpBandStatus(130.0, 70.0, sysOnly))
        // A diastolic with one edge only: the outside direction still counts, within does not.
        val diaHighOnly = bp.copy(value2_low = null, states = bp.states.copy(value2_low = "absent"))
        assertNull(bpBandStatus(110.0, 70.0, diaHighOnly))
        assertEquals("high", bpBandStatus(110.0, 95.0, diaHighOnly))
        assertEquals("normal", bpBandStatus(110.0, 70.0, bp))
        // A draft of blood pressure with nothing accepted judges nothing.
        val member = summaryCase("bp_suggested_only").member_id!!
        assertNull(captureStatus(CaptureDraft(member, "blood_pressure", null, "mmHg", "2026-10-10T12:00:00Z", 110.0, 70.0), ready("bp_suggested_only")))
    }

    @Test fun captureComparesTheDraftWithTheDeliveredPolicyBeforeRounding() {
        val s = summaryCase("complete")
        fun draft(value: Double, unit: String = "mmol/L", at: String = "2026-10-16T12:00:00Z", member: String = s.member_id!!) =
            CaptureDraft(member, "blood_glucose", null, unit, at, value, null)
        val condition = ready("complete")
        val personal = ready("reading_policy_personal")
        assertEquals("normal", captureStatus(draft(9.0), condition))
        assertEquals("high", captureStatus(draft(9.0), personal))
        assertEquals("normal", captureStatus(draft(162.1638, "mg/dL"), condition))
        assertEquals("high", captureStatus(draft(162.1638, "mg/dL"), personal))
        assertEquals(listOf("normal", "normal"), listOf(3.9, 10.0).map { captureStatus(draft(it), condition) })
        assertEquals(listOf("low", "high"), listOf(3.8999999, 10.0000001).map { captureStatus(draft(it), condition) })
        assertEquals(listOf("normal", "normal"), listOf(5.0, 8.0).map { captureStatus(draft(it), personal) })
        assertEquals(listOf("low", "high"), listOf(4.9999999, 8.0000001).map { captureStatus(draft(it), personal) })
        assertEquals("normal", captureStatus(draft(180.182, "mg/dL"), condition))
        assertEquals("high", captureStatus(draft(9.0), ready("accepted:general")))
        // Nothing accepted: the product's suggestion judges nothing (user-owned ranges).
        assertNull(captureStatus(draft(9.0), ready("condition:general")))
        assertNull(captureStatus(draft(9.0), ready("glucose_suggested_only")))
        assertNull(captureStatus(draft(9.0), ready("glucose_condition_suggested_only")))
        // One personal edge (high 10.0 only): only the outside direction is ever reported.
        assertEquals("high", captureStatus(draft(10.1), ready("glucose_high_only")))
        assertNull(captureStatus(draft(9.0), ready("glucose_high_only")))
        assertNull(captureStatus(draft(2.0), ready("glucose_high_only")))
        assertNull(captureStatus(draft(Double.NaN), condition))
        assertNull(captureStatus(draft(9.0, "cups"), condition))
        assertNull(captureStatus(draft(9.0, member = "someone-else"), condition))
        assertNull(captureStatus(draft(9.0, at = "2026-10-17T12:00:00Z"), condition))
        assertNull(captureStatus(draft(9.0), SummaryState.Unavailable()))
        val bp = summaryCase("bp_components")
        fun pair(v: Double, v2: Double?) = CaptureDraft(bp.member_id!!, "blood_pressure", null, "mmHg", "2026-10-10T12:00:00Z", v, v2)
        assertEquals("high", captureStatus(pair(110.0, 95.0), ready("bp_components")))
        assertEquals("high", captureStatus(pair(85.0, 95.0), ready("bp_components")))
        assertNull(captureStatus(pair(110.0, null), ready("bp_components")))
        val water = summaryCase("cumulative_uneven")
        val custom = CaptureDraft(water.member_id!!, "other", "Water intake", "mL", "2026-10-10T12:00:00Z", 15.0, null)
        assertNull(captureStatus(custom, ready("cumulative_uneven")))
        // A per-day total band never judges one logged amount, in any unit.
        assertNull(captureStatus(custom.copy(unit = "L"), ready("cumulative_uneven")))
    }

    @Test fun comparesAdjacentEqualAccountDayWindows() {
        val s = summaryCase("complete")
        fun prior(within: Double) = s.copy(window_start = "2026-09-18T23:00:00Z", window_end_exclusive = "2026-10-02T23:00:00Z",
            percentages = s.percentages!!.copy(within = within), mean = 7.0)
        assertEquals(SummaryComparison.Ready(75.0, 60.0, 15.0), compareMeasurementSummaries(s, prior(60.0), "window_range_share"))
        val mean = compareMeasurementSummaries(s, prior(60.0), "window_mean") as SummaryComparison.Ready
        assertEquals(0.58, mean.delta, 1e-9)
        val steps = summaryCase("cumulative_steps")
        val earlier = steps.copy(window_start = "2026-09-18T18:15:00Z", window_end_exclusive = "2026-10-02T18:15:00Z",
            daily_totals = steps.daily_totals!!.copy(mean = 10.0))
        assertEquals(SummaryComparison.Ready(16.0, 10.0, 6.0), compareMeasurementSummaries(steps, earlier, "window_mean"))
        assertSame(SummaryComparison.Insufficient, compareMeasurementSummaries(s, null, "window_mean"))
        assertSame(SummaryComparison.Insufficient, compareMeasurementSummaries(s, prior(60.0).copy(analytics_tier = "sparse"), "window_mean"))
        assertSame(SummaryComparison.Insufficient, compareMeasurementSummaries(s, prior(60.0).copy(window_end_exclusive = "2026-10-01T23:00:00Z"), "window_mean"))
        assertSame(SummaryComparison.Insufficient, compareMeasurementSummaries(s, prior(60.0).copy(window_start = "2026-09-19T23:00:00Z"), "window_mean"))
        val other = prior(60.0).let { it.copy(resolved_range = it.resolved_range!!.copy(high = 7.8)) }
        assertSame(SummaryComparison.Insufficient, compareMeasurementSummaries(s, other, "window_range_share"))
        assertEquals("Not enough data to compare these windows.", SUMMARY_NOT_COMPARABLE)
    }
}
