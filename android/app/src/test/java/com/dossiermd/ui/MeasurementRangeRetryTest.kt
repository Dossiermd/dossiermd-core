package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.width
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MeasurementRangeRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    // The screen fits its window from the clock, not from `currentDay`: without a fixed clock the
    // 90-day window stops holding these September readings in early December and the page (and its
    // golden) silently becomes the 1-year view.
    private val fixedNow = java.time.Instant.parse("2026-09-08T12:00:00Z").toEpochMilli()
    @Before fun setup() { ActivePerson.memberId = "mem-1"; api = FakeApi().withAdaptiveMeasurementFixture() }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    private fun open(large: Boolean) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if(large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if(large) 2f else 1f) {
            MeasurementsScreen(vm, testSession(), preselectMetric = "blood_pressure", currentDay = LocalDate.of(2026,9,8), currentTimeMillis = fixedNow,
                onLogReading = { _, _, _ -> })
        }
        compose.awaitText("128/82")
        // The page behind the dialog is in its capture: let its statistics land first.
        compose.awaitMeasurementDetail()
        // The page's other reads (ranges, notes, analytics) land on their own and re-lay out the
        // column: a row found before they settle can be gone by the time the scroll reaches it.
        compose.settleFakeApi()
        // The range is the metric page's foot row, no longer behind the hero's details.
        compose.awaitText("Target range")
        compose.onNodeWithText("Target range", substring = false).performScrollTo().performClick()
        compose.awaitText("Reference range · Blood pressure")
    }
    @Test fun failedRangeSaveRetainsAllBoundsAndTargetWithDarkLargeControls() {
        val path = "$base/metric-ranges"
        api.onMethod(path, "PUT", "{}", 503)
        open(true)
        compose.onAllNodesWithText(DECIMAL_HINT).assertCountEquals(1)
        compose.onNodeWithText(DECIMAL_HINT).assert(SemanticsMatcher.keyIsDefined(
            androidx.compose.ui.semantics.SemanticsProperties.HideFromAccessibility))
        val hint = compose.onNodeWithText(DECIMAL_HINT).getUnclippedBoundsInRoot()
        val low = compose.onNodeWithText("Diastolic low (mmHg)").getUnclippedBoundsInRoot()
        val high = compose.onNodeWithText("Diastolic high (mmHg)").getUnclippedBoundsInRoot()
        Assert.assertTrue("The shared hint spans both grid columns", hint.width > low.width * 1.9f)
        Assert.assertTrue("The shared hint is below the range grid", hint.top >= maxOf(low.bottom, high.bottom))
        listOf("Systolic low (mmHg)", "Systolic high (mmHg)", "Diastolic low (mmHg)", "Diastolic high (mmHg)",
            "Target (optional)").forEach { label ->
            compose.onNodeWithText(label).assert(SemanticsMatcher.expectValue(
                androidx.compose.ui.semantics.SemanticsProperties.StateDescription, DECIMAL_HINT))
        }
        // Blood pressure is a pair: systolic and diastolic bands.
        compose.onNodeWithText("Systolic low (mmHg)").performScrollTo().performTextReplacement("112")
        compose.onNodeWithText("Systolic high (mmHg)").performScrollTo().performTextReplacement("132")
        compose.onNodeWithText("Target (optional)").performScrollTo().performTextReplacement("122")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Could not save reference range. Your changes are still here. Try again.")
        compose.onNodeWithText("Systolic low (mmHg)").performScrollTo().assertTextContains("112")
        compose.onNodeWithText("Systolic high (mmHg)").assertTextContains("132")
        compose.onNodeWithText("Target (optional)").performScrollTo().assertTextContains("122")
        compose.onNodeWithText("Could not save reference range. Your changes are still here. Try again.").performScrollTo()
        compose.captureDialog("measurement-range-save-retry-dark-large")
        api.onMethod(path, "PUT",
            """{"id":"bp-band","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","favorite":false}""", 200, 1200)
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled(); compose.onNodeWithText("Cancel").assertIsNotEnabled()
        listOf("Systolic low (mmHg)", "Systolic high (mmHg)", "Diastolic low (mmHg)", "Diastolic high (mmHg)",
            "Target (optional)").forEach { compose.onNodeWithText(it).assertIsNotEnabled() }
        compose.onNodeWithText("Remove my range").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Reference range · Blood pressure").fetchSemanticsNodes().isEmpty() }
        val bodies = api.requestBodies.filter { it.first == "PUT" && it.second == path }.map { it.third }
        Assert.assertEquals(2, bodies.size); Assert.assertEquals(bodies[0], bodies[1])
        val request = gson.fromJson(bodies.last(), MetricRangeUpsert::class.java)
        Assert.assertEquals("mem-1", request.member_id); Assert.assertEquals("blood_pressure", request.metric_type)
        Assert.assertEquals("mmHg", request.unit)
        Assert.assertEquals(112.0, request.low); Assert.assertEquals(132.0, request.high); Assert.assertEquals(122.0, request.target)
        // The PUT replaces the row, so the diastolic band set elsewhere travels with it unchanged.
        Assert.assertEquals(70.0, request.value2_low); Assert.assertEquals(85.0, request.value2_high)
    }
    @Test fun aPersonalRangeIsMarkedYourRangeOnTheCaption() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MeasurementsScreen(vm, testSession(), preselectMetric = "blood_pressure", currentDay = LocalDate.of(2026,9,8), currentTimeMillis = fixedNow,
                onLogReading = { _, _, _ -> })
        }
        compose.awaitText("128/82")
        compose.awaitMeasurementDetail()
        // The fixture's server policy is a personal pair: the caption names it "your range", not "custom".
        compose.awaitText("Target 110–135/70–85 · your range")
        compose.onAllNodesWithText("custom", substring = true).assertCountEquals(0)
    }
    @Test fun failedRemoveMyRangeKeepsTheConfirmationAndRetriesTheExactDelete() {
        val path = "$base/metric-ranges/bp-band"
        api.onMethod(path, "DELETE", "{}", 503)
        open(false)
        // There is no "built-in default" switch any more: removing the range is an explicit action
        // that asks first.
        compose.askToRemoveRange()
        compose.removeConfirmButton().performClick()
        // The failure names what failed (not "save") and keeps the confirmation open for a retry.
        compose.awaitText(RangeCopy.REMOVE_FAILED)
        compose.onAllNodesWithText("Could not save reference range", substring = true).assertCountEquals(0)
        compose.captureDialog("measurement-range-remove-retry-error")
        api.onMethod(path, "DELETE", "{}", 200, 6000)
        compose.removeConfirmButton().performClick()
        compose.awaitText(RangeCopy.REMOVE_RANGE + "…")
        compose.onNodeWithText(RangeCopy.KEEP_RANGE).assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Reference range · Blood pressure").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2, api.requests.count { it == "DELETE $path" })
        Assert.assertFalse(api.requests.any { it == "PUT $base/metric-ranges" })
    }
}
