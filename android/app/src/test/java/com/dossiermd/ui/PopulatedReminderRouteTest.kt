package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.github.takahirom.roborazzi.captureRoboImage
import com.google.gson.Gson
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PopulatedReminderRouteTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val session = androidx.compose.runtime.mutableStateOf(testSession())
    private val person = """{"id":"mem-2","display_name":"Maya Ellison"}"""
    private val reminder = Gson().toJson(EventOut("scheduled-reading", "mem-2", event_type = "measurement",
        scheduled_for = "2026-09-08", scheduled_time = "08:30", status = "scheduled", title = "Blood pressure check", metric_type = "blood_pressure"))
    @Before fun setup() {
        session.value = testSession()
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},$person]""")
            .on("$base/members/mem-2", person).on("$base/events", "[$reminder]")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/metric-ranges", "[]").on("$base/measurements", "[]")
            // Maya's personal target, delivered by the server's summary policy.
            .onSummaryPolicies(FAMILY_ID) { m, metric ->
                if (m == "mem-2" && metric == "blood_pressure") testDelivered("mmHg", 100.0, 140.0, 60.0, 90.0, label = "Personal target") else null
            }
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null }
    private fun render(large: Boolean = false) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            MainShell(vm, AuthState.LoggedIn(session.value), foregroundServices = false, initialDestination = "home")
        }
        // Production notification delivery pushes a validated route over the existing Home
        // stack. Making log the test graph root leaves nothing for Cancel to pop.
        awaitHome()
        compose.runOnIdle { PendingNav.route = "log/scheduled-reading" }
    }
    private fun awaitHome() {
        compose.waitUntil(20_000) {
            compose.onAllNodes((hasText("Today") or hasContentDescription("Today")) and isSelected()).fetchSemanticsNodes().size == 1
        }
    }
    private fun ready() {
        compose.waitUntil(20_000) {
            compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty()
        }
    }
    private fun noWrites() { Assert.assertTrue(api.requests.all { it.startsWith("GET ") }) }
    private fun homeAfterCancel() {
        compose.onNodeWithContentDescription("Close").performClick()
        compose.waitUntil(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        awaitHome()
        noWrites()
    }
    @Test fun reminderUsesTheStandaloneReadingPageInsteadOfTheLegacyDialog() {
        render(); ready()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Close").assertIsDisplayed()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()
        compose.onNodeWithContentDescription("Add something").assertDoesNotExist()
        compose.onNodeWithText("Log a reading", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Recording for Maya Ellison").assertDoesNotExist()
    }
    @Test fun populatedReminderUsesItsPersonAndLockedMetricAndCancelDoesNotCompleteIt() {
        render(); ready()
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        compose.onNodeWithText("Recording for Robert Ellison").assertDoesNotExist()
        compose.onNodeWithText("Weight", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("130")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("85")
        compose.awaitText("Personal target · 100–140 / 60–90")
        compose.onNodeWithText("Within your range", substring = false).assertExists()
        compose.onNodeWithText("Save reading").assertIsEnabled()
        compose.onNodeWithContentDescription("Systolic value")
            .captureRoboImage("src/test/snapshots/actual-shell-reminder-systolic.png", SCREENSHOT_OPTIONS)
        compose.onNodeWithText("Maya", substring = false)
            .captureRoboImage("src/test/snapshots/actual-shell-reminder-person.png", SCREENSHOT_OPTIONS)
        Assert.assertTrue(api.requests.contains("GET $base/members/mem-2"))
        homeAfterCancel()
    }
    @Test fun enlargedDarkReminderKeepsAllEditorInputsReachableWithoutSaving() {
        render(large = true); ready()
        listOf("Blood pressure", "Taken", "Note").forEach {
            compose.onNodeWithText(it, substring = false).performScrollTo().assertIsDisplayed()
        }
        listOf("Systolic value", "Diastolic value").forEach {
            compose.onNodeWithContentDescription(it).performScrollTo().assertIsDisplayed()
        }
        compose.onNodeWithText("Note", substring = false).performClick()
        compose.onNodeWithText("Optional note").performTextInput("Synthetic reminder draft")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("128")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("82")
        compose.onNodeWithText("Save reading").assertIsEnabled()
        compose.awaitText("Personal target · 100–140 / 60–90")
        compose.onNodeWithContentDescription("Systolic value")
            .captureRoboImage("src/test/snapshots/actual-shell-reminder-systolic-large-dark.png", SCREENSHOT_OPTIONS)
        homeAfterCancel()
    }
    @Test fun failedReadOffersRetryInsteadOfFalseMissingReminder() {
        api.on("$base/events", "{}", 503)
        render()
        compose.awaitText("Could not load this reminder. Try again.")
        compose.onNodeWithText("This reminder couldn't be found, or isn't a measurement reminder.").assertDoesNotExist()
        compose.capture("actual-shell-reminder-load-error")
        api.on("$base/events", "[$reminder]")
        compose.onNodeWithText("Try again").performClick()
        ready(); homeAfterCancel()
    }
    @Test fun unresolvedPersonDoesNotOfferAnUnlabelledEditorAndCanRetry() {
        api.on("$base/members/mem-2", "{}", 503)
        render()
        compose.awaitText("Could not load the person for this reminder. Try again.")
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        api.on("$base/members/mem-2", person)
        compose.onNodeWithText("Try again").performClick()
        ready(); homeAfterCancel()
    }
    @Test fun readOnlyAccountKeepsBackAndNeverFetchesOrOpensTheEditor() {
        session.value = testSession(role = "viewer")
        render(large = true)
        compose.awaitText("This account has view-only access.")
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        // A reminder's reading page is a drill-down that names its own person, so the shell gives it
        // no person switcher — the header is complete without waiting for the roster.
        compose.waitForIdle()
        compose.onAllNodes(hasContentDescription("Switch person", substring = true)).assertCountEquals(0)
        Assert.assertFalse(api.requests.contains("GET $base/members/mem-2"))
        // Today may legitimately finish reading mem-1's BP range before navigation.
        // The view-only reminder must never load its mem-2 editor's range context.
        Assert.assertFalse(api.requestUrls.any { url ->
            val request = url.toHttpUrl()
            request.encodedPath == "/$base/measurements/summary" && request.queryParameter("member_id") == "mem-2"
        })
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.capture("actual-shell-reminder-view-only-large-dark")
        compose.onNodeWithContentDescription("Back").performClick()
        awaitHome()
        noWrites()
    }
    @Test fun accountChangeClearsOpenDraftBeforeNewReminderResponse() {
        render(); ready()
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("137")
        api.on("$base/events", "[]", bodyDelayMs = 1200)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "other-synthetic-account")) }
        compose.onNodeWithText("137").assertDoesNotExist()
        compose.onNodeWithText("Recording for Maya Ellison").assertDoesNotExist()
        compose.awaitText("This reminder couldn't be found, or isn't a measurement reminder.")
        compose.onNodeWithContentDescription("Back").performClick()
        noWrites()
    }
}
