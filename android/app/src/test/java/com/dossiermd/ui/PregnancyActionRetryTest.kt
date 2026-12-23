package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PregnancyActionRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = mutableStateOf("2026-08-30")
    private val pregnancy = """{"id":"p1","member_id":"mem-1","due_date":"2026-12-17","last_period_date":"2026-03-12","started_on":"2026-03-12","active":true}"""
    private val log = """{"id":"l1","member_id":"mem-1","pregnancy_id":"p1","kind":"kick_session","started_at":"2026-08-30T09:00:00Z","ended_at":"2026-08-30T09:05:00Z","count":10}"""
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/pregnancies", "[$pregnancy]")
        api.on("$base/pregnancy-logs", "[$log]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    private fun open(scale: Float = 1f, active: Boolean = true) {
        val repo = api.repository()
        compose.renderScreen(fontScale = scale, theme = if (scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            PregnancyScreen(repo, testSession(), currentDay = day.value)
        }
        compose.awaitText(if (active) "Pregnancy settings" else "Start tracking")
    }
    private fun writes(method: String, endpoint: String) = api.requestBodies.filter { it.first == method && it.second == "$base/$endpoint" }
    private fun sameBodies(method: String, endpoint: String) {
        val rows = writes(method, endpoint)
        Assert.assertEquals(2, rows.size)
        Assert.assertEquals(rows[0].third, rows[1].third)
    }
    private fun pickDate(label: String, digits: String) {
        compose.onNodeWithText(label, substring = false).performScrollTo().performTouchInput { click() }
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasAnyAncestor(isDialog())).performTextReplacement(digits)
        compose.onNodeWithText("OK", substring = false).performClick()
    }
    private fun settings() = compose.onNodeWithText("Pregnancy settings").performScrollTo().performClick()

    @Test fun failedStartRetainsDateAndNoteUntilAcknowledged() {
        api.on("$base/pregnancies", "[]")
        api.onMethod("$base/pregnancies", "POST", "{}", 503)
        open(active = false)
        pickDate("Estimated due date", "12172026")
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextInput("Keep this note")
        compose.onNodeWithText("Start tracking", substring = false).performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Keep this note").assertExists()
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN, substring = true).performScrollTo()
        compose.capture("pregnancy-start-failed")
        api.onMethod("$base/pregnancies", "POST", pregnancy, 200, 1200)
        api.on("$base/pregnancies", "[$pregnancy]")
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Notes (optional)").assertIsNotEnabled()
        compose.awaitText("Pregnancy settings")
        sameBodies("POST", "pregnancies")
        val body = JsonParser.parseString(writes("POST", "pregnancies").last().third).asJsonObject
        Assert.assertEquals("2026-12-17", body["due_date"].asString)
        Assert.assertEquals("Keep this note", body["notes"].asString)
        Assert.assertEquals("mem-1", body["member_id"].asString)
    }

    // A new pregnancy follows the family's "Private by default".
    // TWIN: web PregnancyPage.test.tsx, iOS CreateFormWriteRetryTests.
    private fun startedPrivacy(defaultPrivate: Boolean?, shown: Boolean, choose: Boolean? = null): com.google.gson.JsonElement? {
        api.on("$base/pregnancies", "[]")
        api.onMethod("$base/pregnancies", "POST", "{}", 503)
        val session = mutableStateOf(testSession().copy(usage = defaultPrivate?.let { UsageOut(default_private = it) }))
        val repo = api.repository()
        compose.renderScreen { PregnancyScreen(repo, session.value, currentDay = day.value) }
        compose.awaitText("Start tracking")
        pickDate("Estimated due date", "12172026")
        val toggle = compose.onNodeWithContentDescription("Keep private").performScrollTo()
        if (shown) toggle.assertIsOn() else toggle.assertIsOff()
        choose?.let { toggle.performClick() }
        compose.onNodeWithText("Start tracking", substring = false).performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        // The unconfirmed save shows what it sent, whatever the setting becomes.
        compose.runOnIdle { session.value = session.value.copy(usage = UsageOut(default_private = !(choose ?: shown))) }
        toggle.performScrollTo().assertIsNotEnabled()
        if (choose ?: shown) toggle.assertIsOn() else toggle.assertIsOff()
        return JsonParser.parseString(writes("POST", "pregnancies").single().third).asJsonObject["exclude_from_processing"]
    }
    @Test fun aNewPregnancyIsPrivateWhenTheFamilyDefaultIs() = Assert.assertTrue(startedPrivacy(true, shown = true)!!.asBoolean)
    @Test fun aNewPregnancyIsPrivateWhileTheFamilyDefaultIsUnknown() = Assert.assertTrue(startedPrivacy(null, shown = true)!!.asBoolean)
    @Test fun anOffNobodyChoseIsLeftToTheServer() = Assert.assertNull(startedPrivacy(false, shown = false))
    @Test fun anOffThePersonChoseIsSent() = Assert.assertFalse(startedPrivacy(true, shown = true, choose = false)!!.asBoolean)

    @Test fun keepPrivateCanBeChangedOnATrackedPregnancy() {
        api.on("$base/pregnancies", "[${pregnancy.replace("\"active\"", "\"exclude_from_processing\":true,\"active\"")}]")
        api.onMethod("$base/pregnancies/p1", "PATCH", "{}", 503)
        open(); settings()
        val toggle = compose.onNodeWithContentDescription("Keep private")
        toggle.performScrollTo().assertIsOn().performClick()
        compose.awaitText("Couldn't change Keep private.")
        toggle.performScrollTo().assertIsOn()
        compose.capture("pregnancy-keep-private")
        api.onMethod("$base/pregnancies/p1", "PATCH", pregnancy, 200)
        api.on("$base/pregnancies", "[$pregnancy]")
        toggle.performClick()
        compose.waitUntil(10_000) { writes("PATCH", "pregnancies/p1").size == 2 }
        Assert.assertEquals(listOf("""{"exclude_from_processing":false}"""), writes("PATCH", "pregnancies/p1").map { it.third }.distinct())
        compose.settleFakeApi()
        // Reading the pregnancy again may close its settings.
        if (compose.onAllNodesWithText("Pregnancy settings").fetchSemanticsNodes().isNotEmpty()) settings()
        toggle.performScrollTo().assertIsOff()
    }

    @Test fun failedDueDateEditRetainsSelectedDate() {
        api.onMethod("$base/pregnancies/p1", "PATCH", "{}", 503)
        open(); settings()
        pickDate("Due date", "12202026")
        compose.onNodeWithText("Save due date").performScrollTo().performClick()
        compose.awaitText("Couldn't save the due date.")
        compose.onNodeWithText(fmtDate("2026-12-20"), substring = false).assertExists()
        api.onMethod("$base/pregnancies/p1", "PATCH", pregnancy, 200, 1200)
        api.on("$base/pregnancies", "[${pregnancy.replace("2026-12-17", "2026-12-20")}]" )
        compose.onNodeWithText("Save due date").performScrollTo().performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Hide pregnancy settings").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Saving…").fetchSemanticsNodes().isEmpty() }
        sameBodies("PATCH", "pregnancies/p1")
        Assert.assertEquals("2026-12-20", JsonParser.parseString(writes("PATCH", "pregnancies/p1").last().third).asJsonObject["due_date"].asString)
    }

    @Test fun endRetryKeepsOriginalDayRatherThanTheRetryDay() {
        api.onMethod("$base/pregnancies/p1", "PATCH", "{}", 503)
        open(); settings()
        compose.onNodeWithText("Mark pregnancy ended").performScrollTo().performClick()
        compose.awaitText("Couldn't mark this pregnancy ended.")
        compose.runOnIdle { day.value = "2026-08-31" }
        api.onMethod("$base/pregnancies/p1", "PATCH", pregnancy, 200, 1200)
        api.on("$base/pregnancies", "[]")
        compose.onNodeWithText("Mark pregnancy ended").performScrollTo().performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Mark pregnancy ended").assertIsNotEnabled().tapEvenIfDisabled()
        compose.awaitText("Start tracking")
        sameBodies("PATCH", "pregnancies/p1")
        val body = JsonParser.parseString(writes("PATCH", "pregnancies/p1").last().third).asJsonObject
        Assert.assertFalse(body["active"].asBoolean)
        Assert.assertEquals("2026-08-30", body["ended_on"].asString)
    }

    @Test fun pregnancyDeleteFailureKeepsEnlargedConfirmation() = delete(isPregnancy = true)
    @Test fun recentLogDeleteFailureKeepsSameSelectedId() = delete(isPregnancy = false)
    private fun delete(isPregnancy: Boolean) {
        val endpoint = if (isPregnancy) "pregnancies/p1" else "pregnancy-logs/l1"
        api.onMethod("$base/$endpoint", "DELETE", "{}", 503)
        open(if (isPregnancy) 2f else 1f)
        if (isPregnancy) {
            // The confirmation capture includes the page behind it. Settle the independent
            // recent-log read before scrolling Manage into view, as in the log-delete branch.
            compose.awaitText("Last kick session: 10 kicks")
            settings()
            compose.onNodeWithText("Delete", substring = false).performScrollTo().performClick()
        } else {
            // Pregnancy metadata and recent logs are independent reads.
            compose.awaitText("Last kick session: 10 kicks")
            compose.onNodeWithContentDescription("Delete log").performScrollTo().performClick()
        }
        val title = if (isPregnancy) "Delete pregnancy?" else "Delete this kick count?"
        compose.awaitText(title)
        val button = hasText("Delete", substring = false) and hasAnyAncestor(isDialog())
        compose.onNode(button).performClick()
        compose.awaitText(if (isPregnancy) "Couldn't delete this pregnancy." else "Couldn't delete this log.")
        compose.onNodeWithText(title).assertExists()
        if (isPregnancy) compose.captureDialog("pregnancy-delete-failed-large")
        api.onMethod("$base/$endpoint", "DELETE", "", 204)
        api.on("$base/${if (isPregnancy) "pregnancies" else "pregnancy-logs"}", "[]")
        compose.onNode(button).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText(title).fetchSemanticsNodes().isEmpty() }
        compose.awaitText(if (isPregnancy) "Start tracking" else "No logs yet.")
        sameBodies("DELETE", endpoint)
    }
}
