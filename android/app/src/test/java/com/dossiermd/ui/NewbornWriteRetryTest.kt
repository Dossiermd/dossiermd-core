package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NewbornWriteRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID/newborn-logs"
    private var clock = Instant.parse("2026-08-30T12:00:00Z").toEpochMilli()
    private val nursing = """{"id":"n1","member_id":"mem-1","kind":"nursing","started_at":"2026-08-30T11:45:00Z","side":"left"}"""
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on(base, "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    private fun open(scale: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(fontScale = scale, theme = if (scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            NewbornScreen(repo, testSession(), nowMillis = { clock })
        }
        compose.awaitText("Since last feed")
    }
    private fun writes(method: String) = api.requestBodies.filter { it.first == method && it.second.startsWith(base) }

    @Test fun bottleFailureRetainsDraftAndRetriesTheSameCaptureWithoutDuplicateTap() {
        api.onMethod(base, "POST", "{}", 503)
        open(2f)
        compose.onNodeWithText("Feed", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Bottle", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Volume (ml)").performTextInput("120")
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("120").assertExists()
        compose.onNodeWithText("Volume (ml)").assertIsNotEnabled()
        compose.captureDialog("newborn-bottle-save-failed-large")
        // Closing over the unconfirmed feed asks first, and keeping it changes nothing.
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("Keep editing").performClick()
        compose.onNodeWithText("Leave form").assertDoesNotExist()
        compose.onNodeWithText("120").assertExists()
        clock += 600_000
        api.onMethod(base, "POST", """{"id":"b1","member_id":"mem-1","kind":"bottle","started_at":"2026-08-30T12:00:00Z","ended_at":"2026-08-30T12:00:00Z","volume_ml":120}""", 200, 1200)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Log a bottle or pumping session").fetchSemanticsNodes().isEmpty() }
        val rows = writes("POST")
        Assert.assertEquals(2, rows.size)
        Assert.assertEquals(rows[0].third, rows[1].third)
        val body = JsonParser.parseString(rows[1].third).asJsonObject
        Assert.assertEquals(120.0, body["volume_ml"].asDouble, 0.0)
        Assert.assertEquals("2026-08-30T12:00:00Z", body["started_at"].asString)
        Assert.assertEquals(body["started_at"], body["ended_at"])
    }

    @Test fun nursingFinishRetryPreservesTheOriginalEndAndDoesNotRefreshOnFailure() {
        api.on(base, "[$nursing]")
        api.onMethod("$base/n1", "PATCH", "{}", 503)
        open()
        val reads = api.requestBodies.count { it.first == "GET" && it.second == base }
        compose.onNodeWithText("Finish", substring = false).performScrollTo().performClick()
        compose.awaitText("Couldn't finish this session. Retry keeps the recorded finish time.")
        compose.onNodeWithText("Finish", substring = false).assertIsNotEnabled()
        Assert.assertEquals(reads, api.requestBodies.count { it.first == "GET" && it.second == base })
        compose.onNodeWithText("Retry", substring = false).performScrollTo()
        compose.capture("newborn-nursing-finish-failed")
        clock += 600_000
        api.onMethod("$base/n1", "PATCH", nursing, 200, 1200)
        api.on(base, "[]")
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.awaitText("Nothing logged yet")
        val rows = writes("PATCH")
        Assert.assertEquals(2, rows.size)
        Assert.assertEquals(rows[0].third, rows[1].third)
        Assert.assertEquals("2026-08-30T12:00:00Z", JsonParser.parseString(rows[1].third).asJsonObject["ended_at"].asString)
    }

    /** A 3 a.m. mis-tap on a running feed must not delete it: removal asks first (the sibling
     *  trackers all confirm), and a refused delete keeps the confirmation open with the reason. */
    @Test fun historyRemovalAsksFirstAndAFailedDeleteKeepsTheEntryAndTheConfirmation() {
        api.on(base, "[$nursing]")
        api.onMethod("$base/n1", "DELETE", "{}", 503)
        open()
        compose.onNodeWithContentDescription("Remove entry").performScrollTo().performClick()
        compose.awaitText("Remove this entry?")
        Assert.assertEquals(emptyList<String>(), writes("DELETE").map { it.second })
        compose.onNode(hasText("Remove", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Couldn't remove this entry. Retry to try again.")
        compose.onNodeWithText("Remove this entry?").assertExists()
        compose.captureDialog("newborn-delete-confirm-failed")
        api.onMethod("$base/n1", "DELETE", "", 204, 0)
        api.on(base, "[]")
        compose.onNode(hasText("Remove", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Nothing logged yet")
        compose.onAllNodes(isDialog()).fetchSemanticsNodes().let {
            Assert.assertTrue("the confirmation stayed open after the delete succeeded", it.isEmpty())
        }
        Assert.assertEquals(listOf("$base/n1", "$base/n1"), writes("DELETE").map { it.second })
    }

    /** One refused quick log belongs to THAT action. Before this, every quick-log button
     *  read `enabled = !write.pending`, so a single failure made the whole card inert. */
    @Test fun oneRefusedQuickLogLeavesTheOtherActionsTappable() {
        api.onMethod(base, "POST", """{"detail":"nope"}""", 422)
        open()
        compose.onNodeWithText("Nappy", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Wet", substring = false).performScrollTo().performClick()
        // A definite refusal shows the server's reason on that action, beside its Retry.
        compose.awaitText("nope")
        compose.onNodeWithText("Wet", substring = false).assertIsEnabled() // a definite refusal leaves the action tappable (Retry replays it)
        compose.onNodeWithText("Dirty", substring = false).assertIsEnabled()
        compose.onNodeWithText("Feed", substring = false).assertIsEnabled().performClick()
        api.onMethod(base, "POST", """{"id":"n9","member_id":"mem-1","kind":"nursing","started_at":"2026-08-30T12:00:00Z","side":"left"}""", 200)
        compose.onNodeWithText("Nurse · left", substring = false).performScrollTo().assertIsEnabled().performClick()
        compose.waitUntil(10_000) { writes("POST").size == 2 }
        // The nappy's failure is still standing — another action's success did not clear it.
        compose.shows("nope")
        Assert.assertEquals(
            listOf("diaper", "nursing"),
            writes("POST").map { JsonParser.parseString(it.third).asJsonObject["kind"].asString },
        )
    }

    @Test fun quickNappyRetryPreservesTheCapturedPointEvent() {
        api.onMethod(base, "POST", "{}", 503)
        open()
        compose.onNodeWithText("Nappy", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Wet", substring = false).performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Wet", substring = false).assertIsNotEnabled()
        clock += 600_000
        api.onMethod(base, "POST", """{"id":"d1","member_id":"mem-1","kind":"diaper","started_at":"2026-08-30T12:00:00Z","diaper":"wet"}""", 200)
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        // Retry goes as soon as it is tapped, so wait for the write itself too.
        compose.waitUntilShowing(20_000) { writes("POST").size == 2 && compose.countOf("Retry") == 0 }
        val rows = writes("POST")
        Assert.assertEquals(2, rows.size)
        Assert.assertEquals(rows[0].third, rows[1].third)
        val body = JsonParser.parseString(rows[1].third).asJsonObject
        Assert.assertEquals("diaper", body["kind"].asString)
        Assert.assertEquals("wet", body["diaper"].asString)
        Assert.assertEquals("2026-08-30T12:00:00Z", body["started_at"].asString)
        Assert.assertEquals(body["started_at"], body["ended_at"])
    }
}
