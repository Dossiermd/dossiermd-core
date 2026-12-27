package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementOut
import com.google.gson.Gson
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementChartGestureTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private lateinit var readings: List<MeasurementOut>
    private lateinit var today: LocalDate
    private val base = "families/$FAMILY_ID"

    @Before
    fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        today = LocalDate.now()
        readings = (0..4).map { index ->
            val day = today.minusDays((4 - index).toLong())
            MeasurementOut(
                id = "bp-$index",
                member_id = "mem-1",
                metric_type = "blood_pressure",
                unit = "mmHg",
                measured_at = "${day}T${if (index == 4) "07:05" else "08:00"}:00Z",
                value = 101.0 + index,
                value2 = 71.0 + index,
                source = if (index == 4) "voice" else "device",
                source_label = if (index == 4) "Spoken" else "OMRON",
            )
        }
        val gson = Gson()
        // Each hour stands for a DENSE one (300 readings, the fixture's value as their mean): a
        // 90-day window holding at most RAW_PROMOTE_MAX_READINGS readings is re-read raw, and these
        // gestures are the bucketed hero's.
        val buckets = readings.map { reading ->
            mapOf(
                "member_id" to reading.member_id,
                "metric_type" to reading.metric_type,
                "day" to reading.measured_at.substringBefore('T'),
                "grain" to "hour",
                "hour" to reading.measured_at.substring(11, 13).toInt(),
                "count" to 300,
                "mean" to reading.value,
                "min" to reading.value,
                "max" to reading.value,
                "first" to reading.value,
                "last" to reading.value,
                "total" to reading.value * 300,
                "unit" to reading.unit,
                "sources" to listOf(reading.source),
                "value2_mean" to reading.value2,
            )
        }
        api = FakeApi().strict()
            .on(
                "$base/members",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
            )
            .on("$base/notifications", "[]")
            .on("$base/measurements", gson.toJson(readings))
            .on("$base/metric-ranges", "[]")
            // The screen reads a complete summary of each window; none carries a range here.
            .onSummaryPolicies(FAMILY_ID) { _, _ -> null }
            .on(
                "$base/measurements/daily",
                gson.toJson(
                    mapOf(
                        "coverage" to mapOf(
                            "complete" to true,
                            "rebuilding" to false,
                            "truncated" to false,
                        ),
                        "days" to buckets,
                    ),
                ),
            )
            .on("$base/measurement-annotations", "[]")
            .on("$base/workout-sessions", "[]")
    }

    @After
    fun teardown() {
        try {
            api.assertNoUnmatchedRequests()
            assertTrue(
                "Gesture fixture must remain GET-only: ${api.requests.joinToString()}",
                api.requests.all { it.startsWith("GET ") },
            )
        } finally {
            api.stop()
            ActivePerson.memberId = null
            PendingAdd.target = null
            PendingNav.route = null
        }
    }

    @Test fun clearingTheStandaloneGlucosePickerDoesNotComposeAnInvalidWindow() {
        val glucose = readings.map { it.copy(metric_type = "blood_glucose", unit = "mmol/L", value = 5.5, value2 = null) }
        compose.renderScreen { GlucoseAnalyticsCard(glucose, "mmol/L") }
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNodeWithContentDescription("From picker").performClick()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasAnyAncestor(isDialog())).performTextClearance()
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNodeWithText("Choose valid measurement dates.").assertExists()
        compose.onNodeWithContentDescription("From picker").assertExists()
    }

    @Test fun clearingAnEditableMeasurementBoundHidesDependentChartData() {
        val range = androidx.compose.runtime.mutableStateOf(TimeRangeSel("custom", today.minusDays(4).toString(), today.toString()))
        compose.renderScreen { MeasurementChart(points = readings, range = range.value, measurementDates = true) }
        compose.onNodeWithContentDescription("Measurement chart", substring = true).assertExists()
        compose.runOnIdle { range.value = range.value.copy(start = "") }
        compose.onNodeWithText("Choose valid measurement dates.").assertExists()
        compose.onNodeWithContentDescription("Measurement chart", substring = true).assertDoesNotExist()
        compose.runOnIdle { range.value = range.value.copy(start = today.minusDays(4).toString()) }
        compose.onNodeWithContentDescription("Measurement chart", substring = true).assertExists()
    }

    @Test
    fun onePointerChartDragScrubsContinuouslyAndRetainsSelectionWithoutSideEffects() {
        render(Dest.Measurements.route)
        val chart = openChartAndAwaitReads()
        val fullRange = chartSummary()
        val requestsBefore = api.requests.toList()
        val urlsBefore = api.requestUrls.toList()

        chart.performTouchInput { down(percentOffset(0.01f, 0.5f)) }
        awaitTooltip("101/71")

        chart.performTouchInput { moveTo(percentOffset(0.50f, 0.5f)) }
        awaitTooltip("103/73")

        chart.performTouchInput { moveTo(percentOffset(0.99f, 0.5f)) }
        awaitTooltip("105/75")
        chart.performTouchInput { up() }

        compose.onNode(tooltip("105/75")).assertExists()
        compose.onNodeWithText(fullRange, substring = false).assertExists()
        compose.onNodeWithContentDescription("Time range, 90 days. Change").assertExists()
        compose.onNodeWithText("Reset zoom", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Everything logged", substring = false).assertDoesNotExist()
        trendsTab().assertIsSelected()
        compose.runOnIdle {
            assertEquals(requestsBefore, api.requests.toList())
            assertEquals(urlsBefore, api.requestUrls.toList())
        }
    }

    @Test
    fun twoPointerPinchChangesWindowAndResetWithoutChangingRoute() {
        render(Dest.Measurements.route)
        val chart = openChartAndAwaitReads()
        val fullRange = chartSummary()

        chart.performTouchInput {
            down(0, percentOffset(0.32f, 0.5f))
            down(1, percentOffset(0.68f, 0.5f))
            updatePointerTo(0, percentOffset(0.20f, 0.5f))
            updatePointerTo(1, percentOffset(0.80f, 0.5f))
            move()
            up(1)
            up(0)
        }

        compose.awaitText("Reset zoom")
        compose.onNodeWithText(fullRange, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Everything logged", substring = false).assertDoesNotExist()
        trendsTab().assertIsSelected()
        compose.onNodeWithText("Reset zoom", substring = false).performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText(fullRange, substring = false).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Reset zoom", substring = false).assertDoesNotExist()
    }

    @Test
    fun measurementDataKeepsManualDeleteSwipeAndDeviceRowsInert() {
        render(Dest.MeasurementData.route)
        compose.awaitText("105/75 mmHg")
        awaitExactCounts(
            "$base/members" to 2,
            "$base/notifications" to 1,
            "$base/measurements" to 2,
        )
        assertDataQueryShapes()
        // Reads already on their way (the summary) are not the swipes' doing: let them land first,
        // so the comparison below sees only what the gestures cause.
        compose.settleFakeApi()
        val requestsBefore = api.requests.toList()
        val urlsBefore = api.requestUrls.toList()
        val customActions = SemanticsMatcher.keyIsDefined(SemanticsActions.CustomActions)
        val voiceRow = compose.onNode(
            hasAnyDescendant(hasText("105/75 mmHg", substring = false)) and customActions,
            useUnmergedTree = true,
        )
        val actions = voiceRow.fetchSemanticsNode().config[SemanticsActions.CustomActions]
        assertEquals(listOf("Delete"), actions.map { it.label })
        voiceRow.performScrollTo().performTouchInput { swipeLeft() }
        compose.awaitText("Delete reading?")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("Delete reading?", substring = false).assertDoesNotExist()

        compose.onNode(
            hasAnyDescendant(hasText("104/74 mmHg", substring = false)) and customActions,
            useUnmergedTree = true,
        ).assertDoesNotExist()
        compose.onNodeWithText("104/74 mmHg", substring = false, useUnmergedTree = true)
            .performScrollTo()
            .performTouchInput { swipeLeft() }
        compose.onNodeWithText("Delete reading?", substring = false).assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(requestsBefore, api.requests.toList())
            assertEquals(urlsBefore, api.requestUrls.toList())
        }
    }

    private fun render(initialDestination: String) {
        val flags = HIDEABLE_FEATURES.associate { it.key to false } +
            mapOf("measurements" to true, "support" to false)
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 892) {
            MainShell(
                vm,
                AuthState.LoggedIn(testSession().copy(featureFlags = flags)),
                foregroundServices = false,
                initialDestination = initialDestination,
            )
        }
    }

    /** The fixture's readings are blood pressure, so the chart is PAIRED:
     *  its text alternative names both series right after the count. */
    private val CHART_DESCRIPTION = "Measurement chart, 5 hours, systolic and diastolic — hourly mean"

    private fun openChartAndAwaitReads(): SemanticsNodeInteraction {
        compose.awaitText("105/75")
        // The chart is the metric page's hero: nothing to open, only reads to await.
        compose.waitUntil(10_000) {
            compose.onAllNodes(
                hasContentDescription(CHART_DESCRIPTION, substring = true),
            ).fetchSemanticsNodes().isNotEmpty()
        }
        awaitExactCounts(
            "$base/members" to 2,
            "$base/notifications" to 1,
            // The index, the window's two reads, the analytics read, and the series' one all-time probe.
            "$base/measurements/index" to 1,
            "$base/measurements" to 4,
            "$base/metric-ranges" to 1,
            "$base/measurements/daily" to 1,
            "$base/measurement-annotations" to 1,
            "$base/workout-sessions" to 1,
        )
        assertMeasurementQueryShapes()
        return compose.onNodeWithContentDescription(
            CHART_DESCRIPTION,
            substring = true,
        ).performScrollTo()
    }

    private fun awaitExactCounts(vararg expected: Pair<String, Int>) {
        compose.waitUntil(10_000) {
            expected.all { (path, count) -> api.requests.count { it == "GET $path" } >= count }
        }
        compose.runOnIdle {
            expected.forEach { (path, count) ->
                assertEquals("Unexpected GET count for $path", count, api.requests.count { it == "GET $path" })
            }
        }
    }

    private fun assertMeasurementQueryShapes() {
        val urls = api.requestUrls.filter { it.substringBefore('?').endsWith("/$base/measurements") }
        assertEquals(4, urls.size)
        assertEquals(0, urls.count { it.contains("max_points=1000") })
        assertEquals(3, urls.count { it.contains("limit=50") })
        assertEquals(1, urls.count { it.contains("metric_type=blood_pressure") && !it.contains("limit=") })
        // The all-time series probe (sparse-series rules): this series, limit only — no
        // window, so applying an auto-fitted window never re-reads it.
        assertEquals(1, urls.count {
            it.contains("metric_type=blood_pressure") && it.contains("limit=50") && !it.contains("start=")
        })
        assertTrue(urls.all { it.contains("member_id=mem-1") })
    }

    private fun assertDataQueryShapes() {
        val urls = api.requestUrls.filter { it.substringBefore('?').endsWith("/$base/measurements") }
        assertEquals(2, urls.size)
        assertEquals(1, urls.count { it.contains("max_points=100") })
        assertEquals(1, urls.count { it.contains("start=1900-01-01") && it.contains("limit=50") })
        assertTrue(urls.all { it.contains("member_id=mem-1") })
    }

    // The caption states the DATA — both series' readings, 71–105 — never the reference band
    // the scale also holds (it used to read "range 90–120").
    private fun chartSummary(): String = compose.onNode(
        hasText(" · range 71–105 mmHg", substring = true) and hasText(" – ", substring = true),
    ).fetchSemanticsNode().config[SemanticsProperties.Text].single().text

    private fun tooltip(value: String) =
        hasText("$value mmHg ·", substring = true) and
            hasText("Latest hourly mean", substring = true).not()

    private fun awaitTooltip(value: String) {
        compose.waitUntil(10_000) { compose.onAllNodes(tooltip(value)).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun trendsTab() = compose.onAllNodes(
        (hasText("Track") or hasContentDescription("Track")) and isSelectable(),
    )[0]
}
