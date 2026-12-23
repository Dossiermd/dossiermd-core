package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ReportsRedesignTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var destination = ""
    private val reportPath = "families/$FAMILY_ID/members/mem-1/report"
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert"}]""")
            .on("families/$FAMILY_ID/report-templates", """[{"id":"t1","member_id":"mem-1","name":"GP visit pack","sections":["profile"],"window_days":90,"created_at":"2026-08-24"}]""")
            .on("families/$FAMILY_ID/report-schedules", "[]")
            .on(reportPath, report("Robert · full history"))
            .onQuery(reportPath, mapOf("window_days" to "365"), report("Robert · annual window"))
            .onQuery(reportPath, mapOf("window_days" to "30"), report("Robert · monthly window"))
    }
    private fun report(name: String) = """{"member_name":"$name","generated_at":"2026-08-24","expires_at":"2026-09-24","sections":["profile"]}"""
    @After fun teardown() = api.stop()
    private fun open(theme: ThemeMode = ThemeMode.LIGHT, font: Float = 1f, viewer: Boolean = false) {
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = font) {
            ReportsScreen(vm, testSession(role = if (viewer) "viewer" else "owner"),
                onOpenData = { destination = "data" }, onOpenYearReview = { destination = "year" })
        }
        compose.awaitText("GP visit pack")
    }
    @Test fun realIndexUsesSavedDefinitionsAndExistingDestinations() {
        open()
        compose.capture("reports")
        Assert.assertFalse(api.requests.any { it.endsWith("/report") })
        compose.onNodeWithText("Full record export").performClick()
        Assert.assertEquals("data", destination)
        compose.onNodeWithText("Year in review").performClick()
        Assert.assertEquals("year", destination)
    }
    @Test fun darkIndex() { open(ThemeMode.DARK); compose.capture("reports-dark") }
    @Test fun enlargedIndexAndActualBuilder() {
        open(font = 2f)
        compose.capture("reports-large")
        compose.onNodeWithText("Appointment summary").performClick()
        compose.awaitText("Robert · annual window")
        compose.capture("reports-builder-large")
    }
    @Test fun changingDiaryWindowRefetchesPreviewAndBackReturnsToIndex() {
        open()
        compose.onNodeWithText("Appointment summary").performClick()
        compose.awaitText("Robert · annual window")
        api.on(reportPath, report("Robert · full history"), bodyDelayMs = 1500)
        compose.onNodeWithText("30d").performClick()
        compose.onNodeWithText("Robert · annual window").assertDoesNotExist()
        compose.awaitText("Robert · monthly window")
        compose.onNodeWithText("Robert · annual window").assertDoesNotExist()
        compose.capture("reports-builder")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Appointment summary").assertExists()
    }
    @Test fun failedSaveRetainsTemplateNameForRetry() {
        open()
        compose.onNodeWithText("Custom report").performClick()
        compose.awaitText("Robert · full history")
        compose.onNodeWithText("Save as template").performClick()
        compose.onNodeWithText("Template name").performTextInput("Cardiology visit")
        api.on("families/$FAMILY_ID/report-templates", "{}", statusCode = 503)
        compose.onNodeWithText("Save", useUnmergedTree = true).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Cardiology visit").assertExists()
        // Frozen on the sent bytes: Save waits, Retry is the way on.
        org.junit.Assert.assertTrue("Save is disabled while the attempt is unconfirmed",
            compose.onAllNodes(hasText("Save", substring = false) and isNotEnabled()).fetchSemanticsNodes().isNotEmpty())
    }
    @Test fun enlargedTemplateFormKeepsInputAndSaveVisible() {
        open(font = 2f)
        compose.onNodeWithText("Appointment summary").performClick()
        compose.awaitText("Robert · annual window")
        compose.onNodeWithText("Save as template").performScrollTo().performClick()
        compose.onNodeWithText("Template name").performTextInput("Annual visit")
        compose.onNodeWithText("Save", useUnmergedTree = true).assertIsDisplayed().assertIsEnabled()
        compose.captureDialog("reports-save-large")
    }
    @Test fun failedScheduleUpdateKeepsItsCurrentState() {
        api.on("families/$FAMILY_ID/report-schedules", """[{"id":"s1","member_id":"mem-1","template_id":"t1","template_name":"Monthly pack","recipient_email":"robert@example.test","cadence":"monthly","active":true,"password_set":true,"next_run_at":"2026-09-24","created_at":"2026-08-24"}]""")
        open()
        compose.onNodeWithText("Custom report").performClick()
        compose.awaitText("Robert · full history")
        api.on("families/$FAMILY_ID/report-schedules/s1", "{}", statusCode = 503)
        compose.onNodeWithText("Pause").performScrollTo().performClick()
        compose.awaitText("Could not update the schedule. Try again.")
        compose.onNodeWithText("Pause").assertIsEnabled()
        compose.onNodeWithText("Resume").assertDoesNotExist()
    }
    @Test fun failedTemplateDeletionRemainsVisible() {
        open()
        compose.onNodeWithText("Custom report").performClick()
        compose.awaitText("Robert · full history")
        api.on("families/$FAMILY_ID/report-templates/t1", "{}", statusCode = 503)
        compose.onNodeWithText("Delete").performScrollTo().performClick()
        compose.onNodeWithText("Delete template").performClick()
        compose.awaitText("Could not delete the template. Try again.")
        compose.onNodeWithText("GP visit pack").assertExists()
    }
    @Test fun viewerCanPreviewButCannotSaveDefinitions() {
        open(viewer = true)
        compose.onNodeWithText("GP visit pack").performClick()
        compose.awaitText("Robert · full history")
        compose.onNodeWithText("Save as template").assertDoesNotExist()
        compose.onNodeWithText("Delete").assertDoesNotExist()
    }
}
