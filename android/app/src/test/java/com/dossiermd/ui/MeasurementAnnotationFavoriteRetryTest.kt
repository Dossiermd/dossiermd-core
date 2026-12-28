package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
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
class MeasurementAnnotationFavoriteRetryTest {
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
    private fun render(large: Boolean = false) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            MeasurementsScreen(vm, testSession(), preselectMetric = "blood_pressure", currentDay = LocalDate.of(2026,9,8), currentTimeMillis = fixedNow,
                onLogReading = { _, _, _ -> })
        }
        compose.awaitText("128/82")
        // The summary reading precedes the independent raw analytics response. Notes sit
        // below that panel, so await its actual data before scrolling/capturing a stable layout.
        compose.awaitText("Average BP")
        // The other reads (ranges, notes, favourites) land on their own and re-lay out the column:
        // a control found before they settle can be replaced before the action reaches it.
        compose.settleFakeApi()
    }
    private fun notes(count: Int) {
        // The count arrives with the annotations read, which the hero no longer waits in front of.
        compose.awaitText("Chart notes ($count)")
        compose.settleFakeApi()
        compose.onNodeWithText("Chart notes ($count)").performScrollTo().performClick()
    }
    @Test fun failedAnnotationCreateRetainsTextAndDateAtLargeText() {
        val path = "$base/measurement-annotations"
        api.onMethod(path, "POST", "{}", 503)
        render(true); notes(0)
        compose.onNodeWithText("Note (e.g. started insulin)").performScrollTo().performTextInput("Started morning walks")
        compose.onNodeWithText("Add note").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Note (e.g. started insulin)").performScrollTo().assertTextContains("Started morning walks")
        compose.capture("measurement-note-create-retry-dark-large")
        api.onMethod(path, "POST", gson.toJson(MeasurementAnnotationOut("note-1", "mem-1", "blood_pressure", at = "2026-09-08T12:00:00Z", note = "Started morning walks")), 200, 1200)
        compose.retryUnknownWrite()
        compose.awaitText("Saving note…")
        compose.onNodeWithText("Saving note…").assertIsNotEnabled()
        compose.onNodeWithText("Note (e.g. started insulin)").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodes(hasText("Note (e.g. started insulin)") and hasText("Started morning walks")).fetchSemanticsNodes().isEmpty() }
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == path }
        Assert.assertEquals(2, writes.size); Assert.assertEquals(writes[0].third, writes[1].third)
        val body = gson.fromJson(writes.last().third, MeasurementAnnotationCreate::class.java)
        Assert.assertEquals("mem-1", body.member_id); Assert.assertEquals("blood_pressure", body.metric_type)
        Assert.assertEquals("2026-09-08T12:00:00Z", body.at)
    }
    @Test fun failedAnnotationDeletionRetainsRowUntilExactRetrySucceeds() {
        val annotation = MeasurementAnnotationOut("note-1", "mem-1", "blood_pressure", at = "2026-09-08T12:00:00Z", note = "Started morning walks")
        api.on("$base/measurement-annotations", gson.toJson(listOf(annotation)))
        val path = "$base/measurement-annotations/note-1"
        api.onMethod(path, "DELETE", "{}", 503)
        render(); notes(1)
        // The row itself deletes nothing; its own control asks first.
        compose.onNodeWithText(annotation.note).performScrollTo().assertHasNoClickAction()
        compose.onNodeWithContentDescription("Delete note of", substring = true).performClick()
        compose.awaitText("Delete chart note?")
        Assert.assertEquals(0, api.requests.count { it == "DELETE $path" })
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.awaitText("Could not delete chart note. Try again.")
        compose.onNodeWithText(annotation.note).assertExists()
        compose.capture("measurement-note-delete-retry-error")
        api.onMethod(path, "DELETE", "{}", 200, 1200)
        api.on("$base/measurement-annotations", "[]")
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.awaitText("Delete…")
        compose.onNodeWithText("Delete…").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText(annotation.note).fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2, api.requests.count { it == "DELETE $path" })
    }
    @Test fun failedFavoriteKeepsUnpinnedStateAndRetriesExactMetric() {
        val path = "$base/metric-ranges/favorite"
        api.onMethod(path, "PUT", "{}", 503)
        render()
        // The pin is the metric page's own header control now, not a star on a tile.
        val pin = "Pin to Track"
        compose.onNode(hasContentDescription(pin) and hasClickAction())
            .performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.OnClick) { click -> click() }
        compose.waitUntil(10_000) { api.requests.any { it == "PUT $path" } }
        compose.awaitText("Could not update pinned metric. Try again.")
        // The icon follows the server, never the tap: still unpinned, still offering to pin.
        compose.onNodeWithContentDescription(pin).assertExists().assertIsOff()
        // The refusal rides the fixed banner under the header, beside the control that caused it.
        compose.onNodeWithText("Could not update pinned metric. Try again.").assertIsDisplayed()
        compose.capture("measurement-favorite-retry-error")
        api.onMethod(path, "PUT", "{}", 200, 1200)
        compose.onNode(hasContentDescription(pin) and hasClickAction())
            .performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.OnClick) { click -> click() }
        compose.onNodeWithContentDescription(pin).assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodes(hasContentDescription(pin) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        val writes = api.requestBodies.filter { it.first == "PUT" && it.second == path }
        Assert.assertEquals(2, writes.size); Assert.assertEquals(writes[0].third, writes[1].third)
        val body = gson.fromJson(writes.last().third, MetricRangeFavorite::class.java)
        Assert.assertEquals("mem-1", body.member_id); Assert.assertEquals("blood_pressure", body.metric_type)
        Assert.assertTrue(body.favorite)
    }
    @Test fun accountChangeDiscardsFailedAnnotationDraftAndError() {
        val path = "$base/measurement-annotations"
        api.onMethod(path, "POST", "{}", 503)
        val session = androidx.compose.runtime.mutableStateOf(testSession())
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MeasurementsScreen(vm, session.value, preselectMetric = "blood_pressure", currentDay = LocalDate.of(2026,9,8), currentTimeMillis = fixedNow,
                onLogReading = { _, _, _ -> })
        }
        compose.awaitText("128/82")
        // Same wait as [render]: the raw analytics response lands after the summary and must not
        // land between typing the draft and sending it (the CI run showed an empty field, no POST).
        compose.awaitText("Average BP")
        notes(0)
        compose.onNodeWithText("Note (e.g. started insulin)").performScrollTo().performTextInput("Private draft")
        compose.waitUntilShowing(5_000) {
            compose.onAllNodes(hasText("Private draft")).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Add note").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "another-user")) }
        compose.awaitText("128/82")
        notes(0)
        compose.onAllNodesWithText("Private draft").assertCountEquals(0)
        compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN).assertCountEquals(0)
        Assert.assertEquals(1, api.requests.count { it == "POST $path" })
    }

}
