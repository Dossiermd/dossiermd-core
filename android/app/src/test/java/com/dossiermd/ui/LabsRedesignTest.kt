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

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LabsRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val current = LabPanelOut("current", "mem-1", panel_type = "metabolic", panel_name = "Metabolic panel",
        collected_on = "2026-08-24", lab_name = "Meridian Pathology", results = listOf(
            LabResultOut("a", "hba1c", 6.8, unit = "%", ref_low = 4.0, ref_high = 7.0, flag = "normal"),
            LabResultOut("b", "glucose", 7.4, unit = "mmol/L", ref_low = 4.0, ref_high = 7.0, flag = "high"),
            LabResultOut("c", "cholesterol", 5.1, unit = "mmol/L", ref_high = 5.0, flag = "high"),
            LabResultOut("d", "hdl", 1.3, unit = "mmol/L", ref_low = 1.0, flag = "normal"),
            LabResultOut("e", "egfr", 78.0, unit = "mL/min", ref_low = 60.0, flag = "normal"),
            LabResultOut("f", "creatinine", 94.0, unit = "μmol/L", ref_low = 60.0, ref_high = 110.0, flag = "normal")))
    private val earlier = current.copy(id = "earlier", panel_name = "Earlier panel", collected_on = "2026-05-12",
        results = listOf(LabResultOut("prior", "hba1c", 7.1, unit = "%", ref_low = 4.0, ref_high = 7.0, flag = "high")))
    private val other = current.copy(id = "other", member_id = "mem-2", panel_name = "Other person's panel", collected_on = "2026-08-20")
    @Before fun setup() {
        ActivePerson.memberId = null // process-global; start every test on the signed-in person
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert"},{"id":"mem-2","display_name":"Maya"}]""")
            .on("families/$FAMILY_ID/lab-panels", gson.toJson(listOf(current, other, earlier)))
            .on("families/$FAMILY_ID/lab-catalog", gson.toJson(LabCatalog(analytes = listOf(
                AnalyteCatalogEntry("hba1c", "HbA1c"), AnalyteCatalogEntry("glucose", "Fasting glucose"),
                AnalyteCatalogEntry("cholesterol", "Total cholesterol"), AnalyteCatalogEntry("hdl", "HDL"),
                AnalyteCatalogEntry("egfr", "eGFR"), AnalyteCatalogEntry("creatinine", "Creatinine")))))
    }
    @After fun teardown() = api.stop()
    private fun open(theme: ThemeMode = ThemeMode.LIGHT, font: Float = 1f, viewer: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = font) {
            LabsScreen(repo, testSession(role = if (viewer) "viewer" else "owner"))
        }
        compose.awaitText("Metabolic panel")
        compose.onNodeWithText("Metabolic panel").performClick()
        compose.awaitText("HbA1c")
    }
    @Test fun realPanelShowsRangesAndReturnsToIndex() {
        open()
        compose.onNodeWithText("6.8").assertExists()
        compose.onNodeWithText("≤ 5").assertExists()
        compose.onNodeWithText("Compare with ${fmtDate(earlier.collected_on)}").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Trends").assertIsDisplayed().assertIsEnabled()
        compose.capture("labs-panel")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Lab results").assertExists()
    }
    @Test fun darkPanelUsesNeutralReadableFlags() {
        open(ThemeMode.DARK)
        compose.onNodeWithText("Compare with ${fmtDate(earlier.collected_on)}").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Trends").assertIsDisplayed().assertIsEnabled()
        compose.capture("labs-panel-dark")
    }
    @Test fun enlargedPanelPreservesResultRangeAndUnits() {
        open(font = 2f)
        compose.onNodeWithText("6.8 %").assertExists()
        compose.onAllNodesWithText("Range · 4–7").onFirst().assertExists()
        compose.onNodeWithText("Compare with ${fmtDate(earlier.collected_on)}").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Trends").assertIsDisplayed().assertIsEnabled()
        compose.capture("labs-panel-large")
        compose.onNodeWithText("Range · 60–110").performScrollTo()
        compose.onNodeWithText("94 μmol/L").assertIsDisplayed()
        compose.capture("labs-panel-large-lower")
    }
    @Test fun comparisonUsesEarlierPanelForSamePersonAndKind() {
        open()
        compose.onNodeWithText("Compare with ${fmtDate(earlier.collected_on)}").performClick()
        compose.onNodeWithText("7.1").performScrollTo()
        compose.capture("labs-panel-comparison")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("7.1").assertDoesNotExist()
        compose.onNodeWithText("Metabolic panel").assertExists()
    }
    @Test fun viewerCannotDeleteAndTrendFailureCanRetry() {
        api.on("families/$FAMILY_ID/lab-results", "{}", statusCode = 503)
        open(viewer = true)
        compose.onNodeWithText("Delete panel").assertDoesNotExist()
        compose.onNodeWithContentDescription("Panel options").assertDoesNotExist()
        compose.onNodeWithText("Trends").performClick()
        compose.awaitText("Could not load this trend.")
        api.on("families/$FAMILY_ID/lab-results", "[]")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Add another HbA1c result to see a trend.")
    }
    @Test fun failedDeletionKeepsPanelAndConfirmationForRetry() {
        api.on("families/$FAMILY_ID/lab-panels/current", "{}", statusCode = 503)
        open()
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Delete panel").performClick()
        compose.onNodeWithText("Delete").performClick()
        compose.awaitText("Could not delete this panel. Try again.")
        compose.onNodeWithText("Delete").assertIsEnabled()
        api.on("families/$FAMILY_ID/lab-panels/current", "", statusCode = 204)
        api.on("families/$FAMILY_ID/lab-panels", gson.toJson(listOf(earlier)))
        compose.onNodeWithText("Delete").performClick()
        compose.awaitText("Earlier panel")
        compose.onNodeWithText("Metabolic panel").assertDoesNotExist()
    }
    @Test fun failedSaveKeepsEnteredResultsInTheRealForm() {
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("Metabolic panel")
        compose.onNodeWithText("Add lab panel").performClick()
        compose.onNodeWithText("Analyte name").performTextInput("Custom marker")
        compose.onNodeWithText("Value").performTextInput("6.8")
        api.on("families/$FAMILY_ID/lab-panels", "{}", statusCode = 503)
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Custom marker").assertExists()
        compose.onNodeWithText("6.8").assertExists()
        // Frozen on the sent bytes: Save waits, Retry is the way on.
        compose.onNodeWithText("Save results").assertIsNotEnabled()
        Assert.assertTrue(api.requests.contains("POST families/$FAMILY_ID/lab-panels"))
    }

}
