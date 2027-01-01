package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.SeriesSummaryOut
import com.google.gson.Gson
import com.google.gson.JsonObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

// TWIN: web components/AgpChart.test.tsx ↔ iOS AgpChartTests.swift; vectors in
// tests/fixtures/measurement_summary_policy_v1.json "agp" (pinned to the server by
// tests/test_measurement_summary_policy.py::test_agp_vectors_match_the_server_profile).
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class, qualifiers = "en-rUS")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AgpSummaryTest {
    @get:Rule val compose = createComposeRule()
    private val gson = Gson()
    private val root = generateSequence(File(".").absoluteFile) { it.parentFile }
        .first { File(it, "tests/fixtures/measurement_summary_policy_v1.json").isFile }
    private val agp = gson.fromJson(File(root, "tests/fixtures/measurement_summary_policy_v1.json").readText(), JsonObject::class.java)
        .getAsJsonObject("agp")
    private val complete = gson.fromJson(
        gson.fromJson(File(root, "tests/fixtures/measurement_summary_contract_v1.json").readText(), JsonObject::class.java)
            .getAsJsonObject("cases").getAsJsonObject("complete"),
        SeriesSummaryOut::class.java,
    )

    @Before fun setup() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "Europe/London"))
    }
    @After fun cleanup() { DateFormatPrefs.clear() }

    /** A run is [first slot, last slot, n, days observed]. */
    private fun wireProfile(runs: List<List<Int>>, slots: Int = 48) = runs.flatMap { (first, last, n, days) ->
        (first..last).map {
            com.dossiermd.data.AgpSlot(slot = it, from_minute = it * 1440 / slots, to_minute = (it + 1) * 1440 / slots,
                n = n, days_observed = days, p5 = 4.0, p25 = 5.0, p50 = 6.0, p75 = 7.0, p95 = 8.0)
        }
    }

    @Test fun theCoverageVectorsDecideWhetherThereIsAPattern() {
        for (v in agp.getAsJsonArray("coverage")) {
            val o = v.asJsonObject
            val slots = o["slots"].asInt
            // A summary with no count of days decodes to 0.
            val runs = o.getAsJsonArray("runs").map { r -> r.asJsonArray.map { if (it.isJsonNull) 0 else it.asInt } }
            val drawn = agpPattern(agpSlotsFromSummary(wireProfile(runs, slots)), slots)?.size
            assertEquals(o["name"].asString, o["drawn"].takeUnless { it.isJsonNull }?.asInt, drawn)
        }
    }

    @Test fun fingerSticksAtTwoTimesOfDayDrawNoPattern() {
        compose.renderScreen { AgpChart(agpSlotsFromSummary(complete.profile), "mmol/L") }
        compose.onNodeWithText(AGP_NOT_ENOUGH).assertExists()
        compose.onNode(hasContentDescription("overlaid on one 24-hour clock", substring = true)).assertDoesNotExist()
    }

    @Test fun theCompleteWireProfileMapsWithoutRecomputing() {
        val clinical = agp.getAsJsonObject("clinical")
        val slots = agpSlotsFromSummary(complete.profile)
        assertEquals(clinical.getAsJsonArray("slots").map { it.asInt }, slots.map { it.slot })
        assertEquals(clinical.getAsJsonArray("n").map { it.asInt }, slots.map { it.n })
        assertEquals(clinical.getAsJsonArray("p50").map { it.asDouble }, slots.map { it.p50 })
        // A gap at slot 19 splits the runs; nothing bridges 18 → 20.
        assertEquals(2, agpRuns(slots.filter { it.slot != 19 }).size)
        // A slot missing a percentile is a gap, never a forced value.
        val holed = complete.profile.map { if (it.slot == 19) it.copy(p95 = null) else it }
        assertEquals(listOf(18, 20), agpSlotsFromSummary(holed).map { it.slot })
        assertEquals(emptyList<AgpSlot>(), agpSlotsFromSummary(null))
    }

    @Test fun bothAxesAreTitledAsTheirOwnTextNodes() {
        assertEquals("Glucose (mmol/L)", agpYAxisTitle("mmol/L"))
        assertEquals("Glucose (mg/dL)", agpYAxisTitle("mg/dL"))
        assertEquals("Glucose", agpYAxisTitle(null))
        assertEquals("Glucose", agpYAxisTitle("  "))
        val slots = agpSlotsFromSummary(wireProfile(listOf(listOf(0, 47, 14, 14))))
        compose.renderScreen { AgpChart(slots, "mmol/L", low = 3.9, high = 10.0) }
        compose.onNodeWithText("Time of day").assertExists()
        compose.onNodeWithText("Glucose (mmol/L)").assertExists()
        compose.onNode(hasContentDescription("overlaid on one 24-hour clock", substring = true)).assertExists()
        // Each time sits under its own hour, where one string of them drifted off the plot.
        val plot = compose.onNode(hasContentDescription("overlaid on one 24-hour clock", substring = true)).fetchSemanticsNode().boundsInRoot
        for (hour in listOf(6, 12, 18)) {
            val time = compose.onNodeWithText(fmtTime(java.time.LocalTime.of(hour, 0))).fetchSemanticsNode().boundsInRoot
            assertEquals(plot.left + plot.width * hour / 24f, time.center.x, 6f)
        }
        for (word in listOf("Median", "Middle 50%", "5–95% of readings", "Target range")) compose.onNodeWithText(word).assertExists()
    }

    /** 12-hour times at a larger type printed over each other on a phone. */
    @Test fun theClockUnderThePatternNeverOverlaps() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "UTC"))
        try {
            val slots = agpSlotsFromSummary(wireProfile(listOf(listOf(0, 47, 14, 14))))
            compose.renderScreen(widthDp = 328, fontScale = 1.3f) { AgpChart(slots, "mmol/L", low = null, high = null) }
            val times = compose.onAllNodes(hasText("AM", substring = true) or hasText("PM", substring = true)).fetchSemanticsNodes()
                .filter { it.layoutInfo.isPlaced }.map { it.boundsInRoot }.sortedBy { it.left }
            org.junit.Assert.assertTrue(times.size >= 3)
            times.zipWithNext { a, b -> org.junit.Assert.assertTrue("$a $b", a.right <= b.left) }
        } finally { DateFormatPrefs.clear() }
    }
}
