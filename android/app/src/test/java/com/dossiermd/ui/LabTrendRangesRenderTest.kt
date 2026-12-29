package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// Rendered. TwinLogicTest pins the pure helpers (`labTrendRanges`,
// `chartPointRanges`, `withPointRangesSpoken`); this drives the real LabTrendSection →
// MeasurementChart wiring: a trend whose results carry different ranges says so to TalkBack and
// under the chart, and one shared two-sided range draws a band with no such note.
// TWIN: web LabResultsCard (LabTrendBox) ↔ iOS LabTrendSection.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LabTrendRangesRenderTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()

    private val earlier = java.time.LocalDate.now().minusDays(9).toString()
    private val later = java.time.LocalDate.now().minusDays(2).toString()

    @Before fun setup() { api = FakeApi() }
    @After fun teardown() = api.stop()

    private fun result(id: String, on: String, value: Double, low: Double, high: Double) =
        LabTrendPoint(panel_id = "panel-$id", collected_on = on, value = value, unit = "mmol/L",
            ref_low = low, ref_high = high, ref_source = "report", flag = "high", id = id)

    private fun render(points: List<LabTrendPoint>) {
        api.on("families/$FAMILY_ID/lab-results", gson.toJson(points))
        val panels = points.map { p ->
            LabPanelOut(p.panel_id, "mem-1", panel_type = "metabolic", panel_name = "Metabolic panel",
                collected_on = p.collected_on, results = listOf(
                    LabResultOut(p.id, "potassium", p.value, unit = p.unit, ref_low = p.ref_low, ref_high = p.ref_high)))
        }
        val repo = api.repository()
        compose.renderScreen {
            LabTrendSection(repo, FAMILY_ID, "mem-1", panels, catalog = null, session = testSession())
        }
    }

    /** The trend chart's text alternative — the one description that names its date axis. */
    private fun chartDescription(): String {
        val chart = SemanticsMatcher("the trend chart") { node ->
            node.config.getOrNull(SemanticsProperties.ContentDescription).orEmpty().any { "Date axis" in it }
        }
        compose.waitUntilShowing(20_000) { compose.onAllNodes(chart).fetchSemanticsNodes().isNotEmpty() }
        return compose.onNode(chart).fetchSemanticsNode().config[SemanticsProperties.ContentDescription].single()
    }

    @Test fun resultsWithDifferentRangesAreSpokenAndCaptionedAsEachWithItsOwn() {
        render(listOf(result("r1", earlier, 6.9, 3.5, 5.1), result("r2", later, 5.8, 3.6, 5.2)))
        val description = chartDescription()
        assertTrue("\"$description\" should end with the per-result sentence", description.endsWith(" $PER_POINT_RANGES_SPOKEN"))
        compose.onNodeWithText(RANGES_DIFFER_NOTE).assertIsDisplayed()
        // The differ note is the caption; the per-result sentence is spoken, not shown twice.
        compose.onAllNodesWithText(PER_POINT_RANGES_SPOKEN).assertCountEquals(0)
    }

    @Test fun oneSharedTwoSidedRangeIsABandWithNoPerResultNote() {
        render(listOf(result("r1", earlier, 6.9, 3.5, 5.1), result("r2", later, 5.8, 3.5, 5.1)))
        val description = chartDescription()
        assertFalse("\"$description\" should not claim per-result ranges", description.contains(PER_POINT_RANGES_SPOKEN))
        compose.onAllNodesWithText(RANGES_DIFFER_NOTE).assertCountEquals(0)
        compose.onAllNodesWithText(PER_POINT_RANGES_SPOKEN).assertCountEquals(0)
    }

    @Test fun everyLabelIsTheCollectionDayWithNoClockTime() {
        val previous = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "America/New_York"
            render(listOf(result("r1", earlier, 6.9, 3.5, 5.1), result("r2", later, 5.8, 3.5, 5.1)))
            val axis = "Date axis ${fmtShortDate(earlier)} – ${fmtShortDate(later)}."
            assertTrue(chartDescription().contains(axis))
            compose.onNodeWithText("Latest 5.8 mmol/L · ${fmtDate(later)}", substring = false).assertExists()
            compose.onNodeWithText("${fmtDate(earlier)} – ${fmtDate(later)}", substring = true).assertExists()
        } finally {
            DateFormatPrefs.timeZone = previous
        }
    }

    // Lab tests are often months apart, so a short window would open on an empty chart.
    @Test fun theTrendOpensOnAllTimeSoOldResultsShow() {
        val old = java.time.LocalDate.now().minusYears(3).toString()
        render(listOf(result("r1", old, 6.9, 3.5, 5.1), result("r2", later, 5.8, 3.5, 5.1)))
        assertTrue(chartDescription().contains("Date axis ${fmtShortDate(old)} – ${fmtShortDate(later)}."))
        compose.onNodeWithContentDescription("Time range, All time. Change").assertExists()
    }
}
