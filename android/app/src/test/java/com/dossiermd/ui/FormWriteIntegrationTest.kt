package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Real callers, actual HTTP rejections, retained editor fields and retry payloads. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class FormWriteIntegrationTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        api = FakeApi(); ActivePerson.memberId = "mem-1"; PendingAdd.target=null
        val member = MemberDto("mem-1", "Maya Wilson", is_self=true, user_id="user-1")
        api.on("$base/members", gson.toJson(listOf(member, MemberDto("mem-2", "Robert Wilson"))))
        api.on("$base/members/mem-1",gson.toJson(member))
        api.on("$base/members/mem-2",gson.toJson(MemberDto("mem-2","Robert Wilson")))
        api.on("$base/measurements","[]"); api.on("$base/records","[]")
        api.on("$base/metric-ranges","[]"); api.on("$base/usage","{}")
        api.on("$base/condition-catalog","{\"concepts\":[]}")
    }
    @After fun stop() { PendingAdd.target=null; api.stop(); ActivePerson.memberId=null }
    private fun writes(path: String) = api.requestBodies.filter { it.first=="POST" && it.second=="$base/$path" }
    private var readingDone = 0
    /** The ONE reading editor is the route-hosted page; there is no modal copy to open. */
    private fun renderReadingPage(metric: String = "weight") {
        readingDone = 0
        val repo = api.repository()
        compose.renderScreen {
            PersonReadingScreen(repo, testSession(), "mem-1", { readingDone++ }, initialMetric = metric)
        }
        compose.awaitText("Log a reading")
    }
    private fun enterReading() {
        // `renderReadingPage` waits on "Log a reading", which is the page's STATIC title — it
        // renders before the form's fields do, so it proves nothing about this input. Under the
        // loaded unqualified verifyRoborazziDebug fork on 2026-09-19 the field was not yet in the
        // merged semantics tree here, and the failure read "could not find any node ... however
        // the unmerged tree contains 1". Wait for the node this helper is about to type into.
        // (`awaitText`'s own KDoc: wait on a signal only the thing you need can produce.)
        compose.waitUntil(timeoutMillis = 20_000) {
            compose.onAllNodesWithContentDescription("Weight value").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Weight value").performScrollTo().performTextInput("72.5")
        compose.onNodeWithText("Note", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Optional note").performTextInput("Seated after breakfast")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.awaitText("Seated after breakfast")
    }
    private fun readingFailureAndRetry() {
        api.on("$base/measurements","[]",statusCode=503)
        compose.onNodeWithText("Save reading").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("72.5").assertExists()
        compose.onNodeWithText("Seated after breakfast").assertExists()
        Assert.assertEquals(1,writes("measurements").size)
        val original = writes("measurements").single().third
        val originalKey = api.requestIdempotencyKeys.last { it.first == "$base/measurements" }.second
        compose.onNodeWithContentDescription("Weight value").assertIsNotEnabled()
        val created = gson.fromJson(original,MeasurementCreate::class.java)
        Assert.assertEquals("mem-1",created.member_id)
        Assert.assertEquals("Seated after breakfast",created.notes)
        api.on("$base/measurements","[]",bodyDelayMs=700)
        api.onMethod("$base/measurements","POST","""{"id":"saved","idempotent_replay":true}""")
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.waitUntil(5000) { readingDone == 1 }
        Assert.assertEquals(2,writes("measurements").size)
        Assert.assertEquals(original,writes("measurements").last().third)
        Assert.assertEquals(originalKey, api.requestIdempotencyKeys.last { it.first == "$base/measurements" }.second)
    }
    @Test fun readingPageFailureRetainsDraftAndRetryWritesOnce() {
        renderReadingPage()
        enterReading(); readingFailureAndRetry()
    }
    @Test fun reminderUsesSharedEditorAndRetriesTheOriginalSubjectBodyAndKey() {
        api.on("$base/events", """[{"id":"reminder-1","member_id":"mem-1","event_type":"measurement","title":"Weigh in","scheduled_for":"2026-09-07","status":"scheduled","metric_type":"weight"}]""")
        val repo = api.repository()
        compose.renderScreen { LogMeasurementScreen(repo, testSession(), "reminder-1", { readingDone++ }) }
        compose.awaitText("Save reading")
        enterReading(); readingFailureAndRetry()
    }
    @Test fun aCustomSeriesReminderOpensInTheUnitItWasLastLoggedIn() {
        api.on("$base/events", """[{"id":"reminder-1","member_id":"mem-1","event_type":"measurement","title":"Ketones","scheduled_for":"2026-09-07","status":"scheduled","metric_type":"other","custom_metric":"Ketones"}]""")
            .onQuery("$base/measurements", mapOf("metric_type" to "other", "custom_metric" to "Ketones", "limit" to "1"),
                """[{"id":"k","member_id":"mem-1","metric_type":"other","custom_metric":"Ketones","unit":"mmol/L","measured_at":"2026-08-30T08:00:00Z","value":1.1}]""")
        val repo = api.repository()
        compose.renderScreen { LogMeasurementScreen(repo, testSession(), "reminder-1", {}) }
        compose.awaitText("Save reading")
        compose.onAllNodes(hasSetTextAction()).onFirst().performTextInput("1.2")
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(5000) { writes("measurements").isNotEmpty() }
        val unit = com.google.gson.JsonParser.parseString(writes("measurements").first().third).asJsonObject["unit"]
        Assert.assertEquals("mmol/L", unit?.asString)
    }
    @Test fun personScreenHandsLoggingToTheEditorRouteAndNeverWritesInPlace() {
        val vm=testViewModel(api.repository())
        var opened=0
        compose.renderScreen { PersonScreen(vm,testSession(),"mem-1",{}, onLogReading = { opened++ }) }
        compose.awaitText("Log manually")
        compose.onNodeWithText("Log manually").performClick()
        compose.waitUntil(5000) { opened == 1 }
        // The modal copy of this form is gone, so nothing can drift away from the page.
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        Assert.assertTrue(writes("measurements").isEmpty())
    }
    @Test fun measurementsHubHandsLoggingToTheEditorRouteAndNeverWritesInPlace() {
        val vm=testViewModel(api.repository())
        var opened: Pair<String,String>? = null
        compose.renderScreen {
            MeasurementsScreen(vm,testSession(onboarding=mapOf("measurements" to "done")),preselectMetric="weight",
                onLogReading = { member, series, _ -> opened = member to series })
        }
        compose.awaitText("Log a reading")
        compose.onNodeWithText("Log a reading").performClick()
        compose.waitUntil(5000) { opened != null }
        Assert.assertEquals("mem-1" to "weight", opened)
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        Assert.assertTrue(writes("measurements").isEmpty())
    }
    @Test fun allergyCreationFailureRetainsDraftAndSuccessfulRetryCloses() {
        val repo=api.repository()
        compose.renderScreen { AllergiesScreen(repo,testSession(),preselectMemberId="mem-1") }
        compose.awaitText("Add allergy or intolerance")
        compose.onNodeWithText("Add allergy or intolerance").performClick()
        compose.onNodeWithText("Title").performTextInput("Peanuts")
        api.on("$base/records","[]",statusCode=503)
        compose.onNodeWithText("Save",substring=false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Peanuts").assertExists()
        Assert.assertEquals(1,writes("records").size)
        val original=writes("records").single().third
        api.on("$base/records","[]",bodyDelayMs=700)
        api.onMethod("$base/records","POST","""{"id":"new","member_id":"mem-1","record_type":"allergy","title":"Peanuts"}""", bodyDelayMs=700)
        compose.retryUnknownWrite()
        // While the frozen attempt is on the wire the button reads "Saving…" (text, so a screen reader
        // announces it) and is disabled, so a second tap cannot send a second write.
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…",substring=false).assertIsNotEnabled().tapEvenIfDisabled()
        compose.waitUntil(5000) { compose.onAllNodesWithText("Saving…",substring=false).fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2,writes("records").size)
        Assert.assertEquals(original,writes("records").last().third)
    }
    @Test fun readingDraftIsNotRetargetedByTheGlobalPersonSwitcher() {
        renderReadingPage()
        enterReading()
        // The editor is opened FOR a person by its route; the global switcher is not a way to
        // move a half-typed reading onto somebody else behind the user's back.
        compose.runOnIdle { ActivePerson.memberId="mem-2" }
        compose.waitForIdle()
        compose.onNodeWithText("72.5").assertExists()
        api.onMethod("$base/measurements","POST",gson.toJson(MeasurementOut("saved","mem-1","weight","kg","2026-09-08T08:00:00Z",72.5)))
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(5000) { writes("measurements").isNotEmpty() }
        Assert.assertEquals("mem-1", gson.fromJson(writes("measurements").single().third,MeasurementCreate::class.java).member_id)
    }
    @Test fun allergiesMemberSwitchDoesNotRetargetOldDraft() {
        val repo=api.repository()
        compose.renderScreen { AllergiesScreen(repo,testSession()) }
        compose.awaitText("Add allergy or intolerance")
        compose.onNodeWithText("Add allergy or intolerance").performClick()
        compose.onNodeWithText("Title").performTextInput("Peanuts")
        compose.runOnIdle { ActivePerson.memberId="mem-2" }
        compose.waitForIdle()
        compose.onNodeWithText("Peanuts").assertDoesNotExist()
        compose.onNodeWithText("Save",substring=false).assertDoesNotExist()
        Assert.assertTrue(writes("records").isEmpty())
    }
}
