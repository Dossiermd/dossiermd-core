package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import com.dossiermd.data.AnalyteCatalogEntry
import com.dossiermd.data.LabCatalog
import com.dossiermd.data.LabPanelOut
import com.dossiermd.data.LabResultOut
import com.dossiermd.data.LabTrendPoint
import com.dossiermd.ui.theme.DossierMDTheme
import com.google.gson.Gson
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
import org.robolectric.RuntimeEnvironment

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LabsAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private lateinit var back: OnBackPressedDispatcher
    private var destinationBacks = 0

    private val panelA = LabPanelOut(
        id = "panel-a",
        member_id = "mem-1",
        panel_type = "metabolic",
        panel_name = "Panel A",
        collected_on = "2026-09-01",
        results = listOf(LabResultOut("result-a", "marker_a", 11.1, unit = "mmol/L")),
    )
    private val panelB = LabPanelOut(
        id = "panel-b",
        member_id = "mem-1",
        panel_type = "lipid",
        panel_name = "Panel B",
        collected_on = "2026-08-01",
        results = listOf(LabResultOut("result-b", "marker_b", 22.2, unit = "mmol/L")),
    )

    @Before
    fun setup() {
        val base = "families/$FAMILY_ID"
        api = FakeApi().strict()
            .on(
                "$base/members",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""",
            )
            .on("$base/lab-panels", Gson().toJson(listOf(panelA, panelB)))
            .on(
                "$base/lab-catalog",
                Gson().toJson(
                    LabCatalog(
                        analytes = listOf(
                            AnalyteCatalogEntry("marker_a", "Marker A"),
                            AnalyteCatalogEntry("marker_b", "Marker B"),
                        ),
                    ),
                ),
            )
            .onQuery(
                "$base/lab-results",
                mapOf("member_id" to "mem-1", "analyte" to "marker_a"),
                Gson().toJson(
                    listOf(LabTrendPoint("panel-a", "2026-09-01", 11.1, unit = "mmol/L", id = "result-a")),
                ),
            )
            .onQuery("$base/lab-results", mapOf("member_id" to "mem-2", "analyte" to "marker_a"), "[]")
        // ActivePerson is process-global; another test's switch must not pick this screen's person.
        ActivePerson.memberId = null
    }

    @After
    fun teardown() {
        api.stop()
        ActivePerson.memberId = null
    }

    private fun render(widthDp: Int) {
        val repo = api.repository()
        compose.renderScreen(widthDp = widthDp, heightDp = 900) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            BackHandler { destinationBacks++ }
            LabsScreen(repo, testSession())
        }
        compose.awaitText("Panel A")
        compose.awaitText("Panel B")
    }

    private fun renderRestorable(restoration: StateRestorationTester) {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val repo = api.repository()
        restoration.setContent {
            DossierMDTheme {
                back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
                BackHandler { destinationBacks++ }
                LabsScreen(repo, testSession())
            }
        }
        compose.awaitText("Panel A")
        compose.awaitText("Panel B")
    }

    private fun assertRequestsComplete() {
        compose.waitForIdle()
        api.assertNoUnmatchedRequests()
        assertTrue(
            "Labs adaptive fixture must remain read-only: ${api.requests.joinToString()}",
            api.requests.all { it.startsWith("GET ") },
        )
    }

    @Test
    fun at840SelectionKeepsListAndBackLeavesDestination() {
        render(widthDp = 840)

        compose.onNodeWithText("Panel A").performClick()
        compose.awaitText("11.1")
        compose.onNodeWithText("Panel B").assertExists()
        compose.onNode(hasText("Panel A") and isSelectable()).assertIsSelected()
        compose.onNode(hasText("Panel B") and isSelectable()).assertIsNotSelected()
        val listLeft = compose.onNodeWithText("Panel B").fetchSemanticsNode().boundsInRoot.left
        val resultLeft = compose.onNodeWithText("11.1").fetchSemanticsNode().boundsInRoot.left
        assertTrue("detail result should be to the right of the retained list", resultLeft > listLeft)

        compose.onNodeWithText("Panel B").performClick()
        compose.awaitText("22.2")
        compose.onNodeWithText("Panel A").assertExists()
        compose.onNodeWithText("11.1").assertDoesNotExist()
        compose.onNode(hasText("Panel A") and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText("Panel B") and isSelectable()).assertIsSelected()

        compose.runOnIdle { back.onBackPressed() }
        assertEquals(1, destinationBacks)
        assertRequestsComplete()
    }

    @Test
    fun at840ChangingListControlsClearsTheSelectedDetail() {
        render(widthDp = 840)

        compose.onNodeWithText("Panel A").performClick()
        compose.awaitText("11.1")
        compose.onNodeWithContentDescription("Panel type, All panel types. Change").performClick()
        compose.onNodeWithText("Lipid").performClick()
        compose.onNodeWithText("Select a lab panel").assertExists()
        compose.onNodeWithText("11.1").assertDoesNotExist()

        compose.onNodeWithText("Panel B").performClick()
        compose.awaitText("22.2")
        // Switching person with the header chip (which writes ActivePerson) clears the detail.
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.onNodeWithText("Select a lab panel").assertExists()
        compose.onNodeWithText("22.2").assertDoesNotExist()

        compose.awaitText("Panel B")
        compose.onNodeWithText("Panel B").performClick()
        compose.awaitText("22.2")
        compose.onNodeWithText("Abnormal only").performClick()
        compose.onNodeWithText("Select a lab panel").assertExists()
        compose.onNodeWithText("22.2").assertDoesNotExist()
        assertRequestsComplete()
    }

    @Test
    fun at840RestoresSelectedDetailAfterSaveableRecreation() {
        val restoration = StateRestorationTester(compose)
        renderRestorable(restoration)

        compose.onNodeWithText("Panel A").performClick()
        compose.awaitText("11.1")
        compose.onNode(hasText("Panel A") and isSelectable()).assertIsSelected()
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText("11.1")
        compose.onNodeWithText("Panel B").assertExists()
        compose.onNode(hasText("Panel A") and isSelectable()).assertIsSelected()
        assertRequestsComplete()
    }

    @Test
    fun at720SelectionPushesDetailAndDetailBackRestoresList() {
        render(widthDp = 720)

        compose.onNode(hasText("Panel A") and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText("Panel A").performClick()
        compose.awaitText("11.1")
        compose.onNodeWithText("Panel B").assertDoesNotExist()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Panel B")
        compose.onNodeWithText("11.1").assertDoesNotExist()
        assertEquals(0, destinationBacks)
        assertRequestsComplete()
    }
}
