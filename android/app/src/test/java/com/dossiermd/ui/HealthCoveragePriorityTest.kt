package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.health.HealthConnectAccess
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HealthCoveragePriorityTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val priority = listOf("Blood Pressure", "Heart Rate", "Weight", "Steps", "Resting Heart Rate", "Sleep Session", "Blood Glucose", "Oxygen Saturation", "Body Temperature")
    private val types = listOf("Heart Rate", "Steps", "Basal Metabolic Rate", "Weight", "Sleep Session", "Blood Pressure", "Body Temperature", "Resting Heart Rate", "Oxygen Saturation", "Blood Glucose").map { it to (it != "Body Temperature") }
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/health-sources", "{}", statusCode = 503)
            .on("families/$FAMILY_ID/measurements", "[]")
            .on("families/$FAMILY_ID/sleep-entries", "[]")
    }
    @After fun close() { api.stop() }
    @Test fun displayOrderKeepsEveryGrantAndStableExtraTypes() {
        val ordered = healthCoverageDisplayOrder(types)
        Assert.assertEquals(priority, ordered.take(9).map { it.first })
        Assert.assertEquals(listOf("Basal Metabolic Rate"), ordered.drop(9).map { it.first })
        Assert.assertEquals(types.toSet(), ordered.toSet())
        Assert.assertFalse(ordered.single { it.first == "Body Temperature" }.second)
    }
    @Test fun heartRateCoverageShowsItsLatestReading() {
        val row = com.dossiermd.data.MeasurementOut("hr", "mem-1", "heart_rate", "bpm", "2026-09-29T09:00:00Z", 75.0, source_id = "hc")
        Assert.assertEquals(row, latestHealthReading("Heart Rate", listOf(row), "mem-1", "hc"))
    }
    @Test fun normalPartialStateHasReferencePrimaryTypesAndFooter() = render(false)
    @Test fun darkDoubleTextKeepsAllTypesAndFooterReachable() = render(true)
    @Test fun loadedSourceKeepsTotalMeaningInCompactHero() {
        api.on("families/$FAMILY_ID/health-sources", """[{"id":"source-1","member_id":"mem-1","kind":"google_health","label":"Health Connect","reading_count":18772,"last_synced_at":"2026-07-30T12:20:00Z"}]""")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            VitalsScreen(vm, testSession(), {}, accessReader = { HealthConnectAccess(true, false, false, types) })
        }
        compose.awaitText("Total readings encrypted and filed")
        compose.onNodeWithText("18772").assertExists()
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("No reading in past 7 days").fetchSemanticsNodes().size == 8
        }
        compose.onNodeWithText("Total readings encrypted and filed").assertIsDisplayed()
        // Every other More · Data screen (Data quality, Integrations, Import, Reports,
        // Year in review) carries this eyebrow; Health Connect was the one screen missing it.
        compose.onNodeWithText("More · Data", ignoreCase = true).assertExists()
        compose.onNodeWithText("Last synced", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Read on this phone,", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Heart Rate").assertIsDisplayed()
        compose.onNodeWithText("Sync now").assertIsDisplayed().assertIsEnabled()
        compose.capture("health-compact-loaded-source-light")
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
    }
    @Test fun aRunningSyncCanBeCancelled() {
        val repo = api.repository()
        val raw = repo.rawApi
        val stopped = kotlinx.coroutines.CompletableDeferred<Unit>()
        repo.rebindApi(object : com.dossiermd.data.ApiService by raw {
            override suspend fun healthSources(familyId: String, memberId: String?): List<com.dossiermd.data.HealthSourceOut> =
                try { kotlinx.coroutines.awaitCancellation() } finally { stopped.complete(Unit) }
        })
        kotlinx.coroutines.runBlocking { repo.tokens.clearHealthSourceId() }
        val vm = testViewModel(repo)
        compose.renderScreen {
            VitalsScreen(vm, testSession(), {}, accessReader = { HealthConnectAccess(true, false, true, types.map { it.first to true }) })
        }
        compose.awaitText("Sync now")
        compose.runOnIdle { vm.syncHealth(testSession()) }
        compose.awaitText("Cancel sync")
        compose.onNodeWithText("Cancel sync").assertIsDisplayed().assertIsEnabled()
        compose.waitUntilShowing(20_000) { compose.onAllNodesWithText("nothing filed in 7 days", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.capture("health-sync-running-light")
        compose.onNodeWithText("Cancel sync").performClick()
        compose.awaitText("Sync cancelled. Everything sent so far is saved.")
        compose.onNodeWithText("Sync now").assertIsEnabled()
        compose.waitUntil(5_000) { stopped.isCompleted }
        compose.waitForIdle()
        Assert.assertEquals("the stopped sync says nothing more", "Sync cancelled. Everything sent so far is saved.", vm.syncMessage)
        compose.capture("health-sync-cancelled-light")
    }
    // HealthScreen.kt's own plumbing for a caller-supplied back chevron (AppRoot.kt's
    // Dest.Health route is wired to pass it in the same unit of work as the other three
    // ConfirmDialog fixes already wired for Connections/Integrations/API keys).
    @Test fun onBackRendersTheChevronWhenTheCallerSuppliesOne() {
        val vm = testViewModel(api.repository())
        var backTaps = 0
        compose.renderScreen {
            VitalsScreen(vm, testSession(), {}, accessReader = { HealthConnectAccess(true, false, false, types) }, onBack = { backTaps++ })
        }
        compose.awaitText("Sync now")
        compose.onNodeWithContentDescription("Back").performClick()
        Assert.assertEquals(1, backTaps)
    }
    private fun render(large: Boolean) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            VitalsScreen(vm, testSession(), {}, accessReader = { HealthConnectAccess(true, false, false, types) })
        }
        compose.awaitText("Source history couldn't be loaded.")
        compose.awaitText("Blood pressure")
        // Source and recent measurement reads settle independently. The source failure must
        // remain visible, and every granted reference tile must reach its terminal unknown state.
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("Recent data unavailable").fetchSemanticsNodes().size == 8
        }
        compose.onAllNodesWithText("Loading recent readings…").assertCountEquals(0)
        compose.onNodeWithText("Heart Rate", substring = false).assertExists()
        compose.onNodeWithText("Sync now").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Permissions", substring = false).assertIsDisplayed().assertIsEnabled()
        val footerBefore = compose.onNodeWithText("Sync now").getUnclippedBoundsInRoot()
        val bp = compose.onNodeWithContentDescription("Blood Pressure").getUnclippedBoundsInRoot()
        val heartRate = compose.onNodeWithContentDescription("Heart Rate").getUnclippedBoundsInRoot()
        Assert.assertEquals(bp.top, heartRate.top)
        Assert.assertTrue(bp.left < heartRate.left)
        compose.onNodeWithContentDescription("Resting Heart Rate").assertTextEquals("Resting HR")
        compose.onNodeWithContentDescription("Oxygen Saturation").assertTextEquals("SpO₂")
        compose.onNodeWithContentDescription("Sleep Session").assertTextEquals("Sleep")
        compose.capture(if (large) "health-reference-priority-dark-large" else "health-reference-priority-light")
        compose.onNodeWithText("Show 2 more types").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Body Temperature").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Not granted").assertExists()
        compose.onNodeWithText("Basal Metabolic Rate").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Heart Rate", substring = false).assertExists()
        Assert.assertEquals(footerBefore.top, compose.onNodeWithText("Sync now").getUnclippedBoundsInRoot().top)
        compose.onNodeWithText("Permissions", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Read on this phone,", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Sync tools", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Read on this phone,", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Only permitted types are synced.", substring = true).assertExists()
        compose.onNodeWithText("Sync tools", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Read on this phone,", substring = true).assertDoesNotExist()
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
    }
}
