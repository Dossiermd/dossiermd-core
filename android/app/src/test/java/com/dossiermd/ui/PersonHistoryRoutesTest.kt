package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PersonHistoryRoutesTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val person = """{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}"""
    private val gson = Gson()
    private val session = mutableStateOf(testSession())
    private val stamp = Instant.parse("2026-09-08T08:12:00Z")
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        OfflineState.markOnline()
        session.value = testSession()
        api = FakeApi().on("$base/members/mem-1", person)
            .on("$base/members", "[$person,{\"id\":\"mem-2\",\"display_name\":\"Other person\"}]")
            .on("$base/usage", "{}").on("$base/notifications", "[]")
        val day = LocalDate.now(displayZone()).toString()
        api.on("$base/measurements", gson.toJson(listOf(
            canonicalReadingFixture(MeasurementOut("own", "mem-1", "weight", "kg", "${day}T08:12:00Z", 82.0)),
            canonicalReadingFixture(MeasurementOut("foreign", "mem-2", "weight", "kg", "${day}T08:13:00Z", 999.0)))))
    }
    @After fun cleanup() {
        api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null
        OfflineState.markOnline()
    }
    private fun shell(route: String = "person/mem-1", large: Boolean = false,
                      vm: MainViewModel = testViewModel(api.repository())) {
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            MainShell(vm, AuthState.LoggedIn(session.value), foregroundServices = false, initialDestination = route)
        }
    }
    @Test fun personTimelineUsesOnlySelectedMemberAndBackReturnsToProfile() = timeline(false)
    @Test fun darkDoubleTextTimelineKeepsHistoryAndBackReadable() = timeline(true)
    private fun timeline(large: Boolean) {
        shell(large = large)
        compose.awaitText("Timeline")
        val before = api.requestUrls.size
        compose.onNodeWithText("Timeline", substring = false).performClick()
        compose.awaitText("82 kg")
        compose.awaitText("Last 30 days")
        compose.onNodeWithText("999 kg", substring = true).assertDoesNotExist()
        compose.capture(if (large) "person-timeline-large-dark" else "person-timeline-light")
        val feedCalls = api.requestUrls.toList().drop(before).filter {
            listOf("/measurements?", "/sleep-entries?", "/supplement-intakes?", "/doses?", "/supplements?").any(it::contains)
        }
        Assert.assertTrue(feedCalls.isNotEmpty())
        Assert.assertTrue(feedCalls.all { it.contains("member_id=mem-1") })
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Log manually")
        compose.onNodeWithText("Profile", substring = false).assertExists()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun linkedTimelineNeverFetchesHealthAndFailedPersonReadCanRetry() {
        api.on("$base/members/mem-1", "{}", 503)
        shell("person/mem-1/timeline")
        compose.awaitText("Could not load this person. Try again.")
        Assert.assertTrue(api.requests.none { it.contains("/measurements") || it.contains("/sleep-entries") })
        api.on("$base/members/mem-1", person.dropLast(1) + ",\"linked_unit_name\":\"Connected family\"}", 200)
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Health details are managed in Connected family")
        Assert.assertTrue(api.requests.none { it.contains("/measurements") || it.contains("/sleep-entries") })
    }
    @Test fun accountSwitchClearsTimelineBeforeTheNewPersonRead() {
        shell("person/mem-1/timeline")
        compose.awaitText("82 kg")
        api.on("$base/members/mem-1", "{}", 403)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "other-account")) }
        compose.awaitText("Could not load this person. Try again.")
        compose.onNodeWithText("82 kg", substring = true).assertDoesNotExist()
        compose.onNodeWithText("999 kg", substring = true).assertDoesNotExist()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun personManualActionOpensRealPageAndBackDoesNotWrite() {
        shell(); compose.awaitText("Log manually")
        compose.onNodeWithText("Log manually").performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Close").assertIsDisplayed()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Save reading").assertIsDisplayed().assertIsNotEnabled()
        compose.onNodeWithContentDescription("Close").performClick()
        compose.awaitText("Log manually")
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun knownOfflineHomeOpensReadingFromTheShellRosterWithoutWaitingForAnotherPersonRead() {
        val vm = compose.loggedInTestViewModel(api.repository(), session.value)
        // Tokenless restore resets the offline marker; establish it after restore has settled.
        OfflineState.markOffline(stamp.toEpochMilli())
        shell("home", vm = vm)
        compose.awaitText("Log a reading anyway")
        compose.awaitText("Robert")

        api.on("$base/members", "[$person]", bodyDelayMs = 15_000)
        api.on("$base/members/mem-1", person, bodyDelayMs = 15_000)
        compose.onNodeWithText("Log a reading anyway").performClick()

        compose.waitUntil(1_000) {
            compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Loading person…").assertDoesNotExist()
        compose.onNodeWithText("Save reading").assertIsDisplayed()
    }

    @Test fun populatedManualReadingUsesTheStandaloneV3EditorHierarchy() {
        api.onSummaryPolicies(FAMILY_ID) { m, metric -> if (m == "mem-1" && metric == "blood_pressure") testDelivered("mmHg", 110.0, 135.0, 70.0, 85.0, label = "Personal target") else null }
        api.on("$base/measurements", gson.toJson(listOf(
            canonicalReadingFixture(MeasurementOut("bp-1", "mem-1", "blood_pressure", "mmHg", "2026-09-06T08:12:00Z", 129.0, 81.0)),
            canonicalReadingFixture(MeasurementOut("bp-2", "mem-1", "blood_pressure", "mmHg", "2026-09-07T08:12:00Z", 132.0, 83.0)),
        )))

        shell("person/mem-1/reading")
        compose.awaitText("Log a reading")

        compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Close").assertIsDisplayed()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()
        compose.onNodeWithContentDescription("Add something").assertDoesNotExist()
        compose.onNodeWithText("Metric", substring = false).assertIsDisplayed()
        compose.awaitText("Robert ▾")
        compose.onNodeWithText("Recording for Robert Ellison").assertDoesNotExist()

        compose.onNodeWithContentDescription("Systolic value").performTextInput("138")
        compose.onNodeWithContentDescription("Diastolic value").performTextInput("86")
        compose.awaitText("Personal target · 110–135 / 70–85")
        compose.onNodeWithText("Above your range", substring = false).assertIsDisplayed()
        // Keep the real shell journey, but give its Taken row a stable time before capture.
        // The row's "Today" is anchored to the form's captured day, even across midnight.
        compose.onNodeWithText("Taken", substring = false).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Taken time picker").performClick()
        val twelveHour = DateFormatPrefs.context.hourCycle == "h12"
        // The picker opens at the current time. In the 9 o'clock hour (09:xx or 21:xx) the header's hour
        // chip carries the same "9 o'clock" description as the dial, so take the dial's (the last).
        compose.onAllNodesWithContentDescription(if (twelveHour) "9 o'clock" else "9 hours").onLast().performClick()
        compose.onNodeWithContentDescription("Select minutes").performClick()
        // In minute :00 the header's minute chip also reads "0 minutes" (as the hour line above), so take the dial's (the last).
        compose.onAllNodesWithContentDescription("0 minutes").onLast().performClick()
        if (twelveHour) compose.onNodeWithText("AM", substring = false).performClick()
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithText("Today, ${fmtTime("09:00")} ▾", substring = false).assertExists()
        compose.onNodeWithText("Taken", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Note", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Optional", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Taken date").assertDoesNotExist()
        compose.onNodeWithText("Taken time").assertDoesNotExist()
        // Collapsed, not absent: every metric and every unit is one tap away on the PAGE, which
        // is the only reading editor there is.
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("More measurements", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Time zone:", substring = true).assertDoesNotExist()
        // Set an evening time through the real picker. (An earlier version drove the 24-hour dial to
        // 10:43 PM; the account hour cycle now gives en-US an AM/PM dial whose pointer snaps
        // that geometry to :45, so the 45-minute label is chosen directly.)
        compose.onNodeWithText("Taken", substring = false).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Taken time picker").performClick()
        compose.onNodeWithContentDescription("Select hour").performClick()
        // The dial follows the account's hour cycle (account format context), like the 09:00 step above.
        val twelveHourDial = DateFormatPrefs.context.hourCycle == "h12"
        compose.onAllNodesWithContentDescription(if (twelveHourDial) "10 o'clock" else "22 hours", useUnmergedTree = true)
            .onLast().performClick()
        if (twelveHourDial) compose.onNodeWithText("PM", substring = false).performClick()
        compose.onNodeWithContentDescription("Select minutes").performClick()
        compose.onNodeWithContentDescription("45 minutes", useUnmergedTree = true).performClick()
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNodeWithText("Done", substring = false).performClick()
        val taken = compose.onAllNodesWithText("Today, ", substring = true).fetchSemanticsNodes()
            .map { it.config.toString() }
        check(taken.any { "Today, ${fmtTime("22:45")}" in it }) { "Taken row reads $taken" }
        compose.capture("person-manual-reading-v3-reference")
    }
    @Test fun metricTabsStayInsideTheStandaloneEditorShell() {
        shell("person/mem-1/reading")
        compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty() }

        listOf("Weight", "Glucose", "Heart rate", "BP").forEach { tab ->
            compose.onNodeWithText(tab, substring = false).performClick()
            compose.waitForIdle()

            compose.onNodeWithContentDescription("Close").assertIsDisplayed()
            compose.onNodeWithContentDescription("Back").assertDoesNotExist()
            compose.onNodeWithContentDescription("Add something").assertDoesNotExist()
            compose.onNodeWithText("Metric", substring = false).assertIsDisplayed()
            compose.onNodeWithText("Taken", substring = false).assertIsDisplayed()
            compose.onNodeWithText("Note", substring = false).assertIsDisplayed()
            compose.onNodeWithText("Taken date").assertDoesNotExist()
            compose.onNodeWithText("Time zone:", substring = true).assertDoesNotExist()
        }
    }
    @Test fun selectedPersonHeaderTargetsTheSavedReading() {
        api.on("$base/members/mem-2", """{"id":"mem-2","display_name":"Other person"}""")
        api.onMethod(
            "$base/measurements",
            "POST",
            gson.toJson(canonicalReadingFixture(MeasurementOut("saved", "mem-2", "blood_pressure", "mmHg", stamp.toString(), 120.0, 80.0))),
            200,
        )

        shell("person/mem-1/reading")
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Robert ▾", substring = false).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Systolic value").performTextInput("99")
        compose.onNodeWithContentDescription("Diastolic value").performTextInput("66")
        compose.onNodeWithText("Robert ▾", substring = false).performClick()
        compose.onNodeWithText("Other person", substring = false).performClick()
        compose.awaitText("Other ▾")
        // The typed pair survives the switch (the chip re-targets the reading, it does not reset
        // it), so correcting it is a replacement rather than an append.
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("99")
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("120")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("80")
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "POST" } }

        val body = JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
        Assert.assertEquals("mem-2", body["member_id"].asString)
        Assert.assertEquals(120.0, body["value"].asDouble, 0.0)
        Assert.assertEquals(80.0, body["value2"].asDouble, 0.0)
    }
    @Test fun viewerCannotOpenManualEditorOrFetchItsHealthContext() {
        session.value = testSession(role = "viewer")
        shell("person/mem-1/reading")
        compose.awaitText("This account has view-only access.")
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.contains("/measurements") || it.contains("/ranges") })
    }
    @Test fun manualLightRetainsExactReadingOnFailureAndRetries() = manual(false)
    @Test fun manualDarkDoubleTextPreservesPairAndFixedSave() = manual(true)
    private fun manual(large: Boolean) {
        val repo = api.repository(); var done = 0
        api.on("$base/measurements", gson.toJson(listOf(
            canonicalReadingFixture(MeasurementOut("recent", "mem-1", "blood_pressure", "mmHg", "2026-09-07T08:00:00Z", 128.0, 82.0)))))
        api.onSummaryPolicies(FAMILY_ID) { m, metric -> if (m == "mem-1" && metric == "blood_pressure") testDelivered("mmHg", 110.0, 135.0, 70.0, 85.0, label = "Personal target") else null }
        api.onMethod("$base/measurements", "POST", "{}", 503)
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            PersonReadingScreen(repo, session.value, "mem-1", { done++ }, stamp)
        }
        compose.awaitText("Log a reading")
        compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Close").assertIsDisplayed()
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextInput("138")
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextInput("86")
        compose.awaitText("Personal target · 110–135 / 70–85")
        // Compact full-page steppers keep the same directly editable clinical values.
        compose.onNodeWithContentDescription("Increase Systolic").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("139")
        compose.onNodeWithContentDescription("Decrease Systolic").performClick()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("138")
        compose.onNodeWithText("Note", substring = false).performScrollTo().performClick()
        compose.awaitText("Optional note")
        compose.onNodeWithText("Optional note").performTextInput("Seated after five minutes")
        compose.onNodeWithText("Done").performClick()
        compose.awaitText("Seated after five minutes")
        val takenBounds = compose.onNodeWithText("Taken", substring = false).getUnclippedBoundsInRoot()
        val noteBounds = compose.onNodeWithText("Note", substring = false).getUnclippedBoundsInRoot()
        Assert.assertTrue("Taken precedes Note", takenBounds.bottom <= noteBounds.top)
        compose.onNodeWithText("Custom unit").assertDoesNotExist()
        compose.onNodeWithText("Taken date").assertDoesNotExist()
        compose.onNodeWithText("Taken time").assertDoesNotExist()
        // Closing the note editor can leave a different bring-into-view offset. Pin the
        // body to its start after focus/layout settles, keeping the save footer fixed.
        compose.waitForIdle()
        val form = compose.onNode(hasScrollAction() and hasAnyDescendant(hasText("Taken", substring = false)))
        val scroll = form.fetchSemanticsNode().config[SemanticsProperties.VerticalScrollAxisRange]
        form.performSemanticsAction(SemanticsActions.ScrollBy) { it(0f, -scroll.value()) }
        compose.waitForIdle()
        Assert.assertEquals("Capture starts at the top of the reading form", 0f, scroll.value(), 0f)
        compose.onNodeWithText("Metric", substring = false).assertIsDisplayed()
        compose.capture(if (large) "person-manual-reading-large-dark" else "person-manual-reading-light")
        compose.onNodeWithText("Save reading").assertIsDisplayed().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        Assert.assertEquals(0, done)
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("138")
        compose.onNodeWithContentDescription("Diastolic value").assertTextContains("86")
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        api.onMethod("$base/measurements", "POST", gson.toJson(canonicalReadingFixture(MeasurementOut("saved", "mem-1", "blood_pressure", "mmHg", stamp.toString(), 138.0, 86.0))), 200)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntil(20_000) { done == 1 }
        val writes = api.requestBodies.filter { it.first == "POST" }
        Assert.assertEquals(2, writes.size); Assert.assertEquals(writes[0].third, writes[1].third)
        val keys = api.requestIdempotencyKeys.filter { it.first == "$base/measurements" }.map { it.second }
        Assert.assertEquals(2, keys.size)
        Assert.assertTrue(!keys.first().isNullOrBlank())
        Assert.assertEquals(keys.first(), keys.last())
        val body = JsonParser.parseString(writes[1].third).asJsonObject
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals(stamp.toString(), body["measured_at"].asString)
        Assert.assertEquals("Seated after five minutes", body["notes"].asString)
        Assert.assertEquals(138.0, body["value"].asDouble, 0.0)
        Assert.assertEquals(86.0, body["value2"].asDouble, 0.0)
    }
    @Test fun historyConvertsCompatibleUnitsAndRejectsForeignMemberMetricAndUnits() {
        val rows = listOf(canonicalReadingFixture(MeasurementOut("a", "mem-1", "weight", "kg", "2026-09-01", 82.0)),
            canonicalReadingFixture(MeasurementOut("b", "mem-2", "weight", "kg", "2026-09-02", 999.0)),
            canonicalReadingFixture(MeasurementOut("c", "mem-1", "weight", "lb", "2026-09-03", 180.0)),
            canonicalReadingFixture(MeasurementOut("d", "mem-1", "blood_glucose", "kg", "2026-09-03", 4.0)),
            canonicalReadingFixture(MeasurementOut("e", "mem-1", "weight", "cups", "2026-09-04", 180.0)))
        val history = manualReadingHistory(rows, "mem-1", "weight", "kg", null)
        Assert.assertEquals(listOf("a", "c"), history.map { it.id })
        Assert.assertTrue(history.all { it.unit == "kg" })
        Assert.assertEquals(81.6466266, history.last().value, 1e-8)
        Assert.assertEquals(180.0, rows[2].value, 0.0)
        Assert.assertEquals("lb", rows[2].unit)
    }
}
