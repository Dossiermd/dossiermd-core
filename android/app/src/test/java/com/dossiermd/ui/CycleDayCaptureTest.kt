package com.dossiermd.ui

import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.drainOfflineQueue
import com.google.gson.JsonParser
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import okhttp3.mockwebserver.MockResponse

/**
 * The cycle day editor: each "Log a day" chip opens the editor on its OWN field (design frame
 * v3-61 — six chips, not five that all open the same blank form), an offline day is captured
 * rather than lost to a socket wait and says so where it was logged, and a rejected day keeps its
 * draft and its reason.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CycleDayCaptureTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val today = "2026-09-07"
    private val session = testSession()
    private val members =
        """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","sex":"female"}]"""
    private val logs =
        """[{"id":"c1","member_id":"mem-1","logged_on":"2026-09-01","flow":"medium","symptoms":[],"exclude_from_processing":true}]"""

    // `tmp.root` only exists once the rule has run; built on first use, inside a test.
    private val vault by lazy {
        OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 5 }, "AES") }.also { v ->
            v.setActiveScope("user-1", FAMILY_ID)
            v.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, members)
            v.write("user-1", FAMILY_ID, VaultDatasets.CYCLE_LOGS, logs)
            v.write("user-1", FAMILY_ID, VaultDatasets.EVENTS, "[]")
            v.write("user-1", FAMILY_ID, VaultDatasets.PREGNANCIES, "[]")
        }
    }

    @Before fun setup() {
        ActivePerson.memberId = null
        // Process-global, and the rejected day's premise is an ONLINE save: a flag another class
        // left raised would capture the day offline instead of showing the server's reason.
        OfflineState.markOnline()
        api = FakeApi()
    }

    /** The repository whose token store [render] wrote a session into, so [teardown] can clear it. */
    private var rendered: DossierMDRepository? = null

    @After fun teardown() {
        // The session [render] stores is PROCESS-GLOBAL: `preferencesDataStore("mm_session")`
        // caches one DataStore per JVM, so a token left behind here makes every later test class
        // in the same fork restore a signed-in app — `GET me` against its fixture, and no
        // `AuthState.LoggedOut` for the harnesses that wait on one. Clear it, as
        // WorkoutCaptureWorkflowTest and MainViewModelOfflineRecoveryTest already do.
        runBlocking { rendered?.tokens?.clear() }
        rendered = null
        OfflineState.markOnline(); api.stop(); ActivePerson.memberId = null
    }

    private fun render(repo: DossierMDRepository) {
        // MainViewModel.restore() signs a token-less app out, and signing out WIPES the vault —
        // the screen would then compose with no queue at all. A stored session is what the real
        // app has here.
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        rendered = repo
        val vm = testViewModel(repo)
        compose.renderScreen(heightDp = 1080) {
            CycleScreen(vm, session, preselectMemberId = "mem-1", currentDay = today)
        }
        compose.awaitText("Log a day")
    }

    private fun saveDay() {
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasText("Save day") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Save day").performScrollTo().performClick()
    }

    private fun queue(repo: DossierMDRepository) = runBlocking { repo.offlineQueue()!!.snapshot() }

    /** Every chip has its own effect — none of them opens the same blank editor. */
    @Test fun everyLogADayChipPreselectsItsOwnField() {
        assertEquals(
            listOf("Bleeding", "Spotting", "Symptoms", "Temperature", "LH test", "Intimacy"),
            CYCLE_LOG_CHIPS.map { it.second },
        )
        assertEquals(CycleDayPrefill(flow = "medium", focus = "flow"), cycleChipPrefill("bleeding"))
        assertEquals(CycleDayPrefill(flow = "spotting", focus = "flow"), cycleChipPrefill("spotting"))
        assertEquals(CycleDayPrefill(focus = "symptoms"), cycleChipPrefill("symptoms"))
        assertEquals(CycleDayPrefill(focus = "bbt"), cycleChipPrefill("temperature"))
        assertEquals(CycleDayPrefill(focus = "lh_test"), cycleChipPrefill("lh_test"))
        assertEquals(CycleDayPrefill(focus = "intimacy"), cycleChipPrefill("intimacy"))
        // Distinct effects, one per chip — the whole point of the finding.
        assertEquals(
            CYCLE_LOG_CHIPS.size,
            CYCLE_LOG_CHIPS.map { cycleChipPrefill(it.first) }.toSet().size,
        )
        // Nothing is guessed for a chip nobody tapped.
        assertEquals(CycleDayPrefill(), cycleChipPrefill(""))
    }

    @Test fun eachChipOpensTheEditorOnItsOwnFlowAndAnOfflineDayIsCapturedInPlace() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vault)
        render(repo)

        // "Spotting" first: while the editor is shut, the chip is the only node with that word.
        compose.onNodeWithText("Spotting", substring = false).performScrollTo().performClick()
        // The chip names the field it opened, so the editor is not a second anonymous "Log a day".
        compose.awaitText("Log a day · Spotting")
        // Offline the unit's privacy default can't be read, so the day's privacy is chosen here.
        compose.onNodeWithContentDescription("Keep this day private").performScrollTo().performClick()
        saveDay()
        compose.awaitText(OFFLINE_RECEIPT)

        val queued = queue(repo).single()
        assertEquals("cycle_log", queued.kind)
        assertEquals("cycle-logs", queued.pathSuffix)
        assertEquals("POST", queued.method)
        assertTrue(queued.idempotencyKey, queued.idempotencyKey.matches(Regex("[0-9a-f]{8}-[0-9a-f-]{27}")))
        val body = JsonParser.parseString(queued.bodyJson).asJsonObject
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals(today, body["logged_on"].asString)
        // The chip preselected the flow it names — a blank editor would have sent no flow at all.
        assertEquals("spotting", body["flow"].asString)
        // The session restore is allowed to keep probing /me — that is how the app notices it is
        // back. The DAY must not have gone anywhere near the wire.
        assertTrue(
            "a known-offline day reached the network: ${api.requests}",
            api.requests.none { !it.startsWith("GET ") },
        )

        // The calendar says it in words, not by tint alone, and names the day for TalkBack.
        compose.onNodeWithText("1 day is saved on this device, waiting to send.").performScrollTo().assertIsDisplayed()
        val queuedCells = compose.onAllNodes(hasContentDescription("queued", substring = true))
            .fetchSemanticsNodes().size
        assertEquals("exactly the captured day is marked queued", 1, queuedCells)
        compose.capture("cycle-day-queued-offline")

        // A different chip is a different field, not the same blank editor reopened. ("Bleeding"
        // is not one of the flow labels, so it stays unambiguous with the editor open.)
        compose.onNodeWithText("Bleeding", substring = false).performScrollTo().performClick()
        compose.awaitText("Log a day · Bleeding")
        // The day's first save hasn't sent: a second would name no revision and be refused as a
        // conflict on replay, so it waits and says why.
        compose.onNodeWithText("Save day").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText(CYCLE_DAY_SENDING).assertExists()
        assertEquals(1, queue(repo).size)
    }

    @Test fun aRejectedDayKeepsTheDraftAndTheReasonAndQueuesNothing() {
        api.on("$base/members", members)
        api.on("$base/cycle-logs", logs)
        api.on("$base/events", "[]")
        api.on("$base/pregnancies", "[]")
        api.on("$base/usage", """{"default_private":true}""")
        api.on(
            "$base/cycle-preference",
            """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""",
        )
        api.onMethod("$base/cycle-logs", "POST", """{"detail":"bbt out of range"}""", 422)
        val repo = api.repository(vault)
        render(repo)

        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.awaitText("Log a day · Symptoms")
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Cramps all evening")
        // A typed draft lost to a late recomposition leaves Save disabled until the 20 s wait runs out
        // (CI, 2026-11-05). Check it landed, so a recurrence fails here and says so.
        compose.waitUntilShowing(5_000) {
            compose.onAllNodes(hasText("Cramps all evening")).fetchSemanticsNodes().isNotEmpty()
        }
        saveDay()
        compose.awaitText("bbt out of range")

        // The sender refused an already-durable capture. It must remain visible and parked.
        val refused = queue(repo).single()
        assertEquals(422, refused.failureStatus)
        assertTrue(!refused.willReplay)
        assertEquals("Cramps all evening", JsonParser.parseString(refused.bodyJson).asJsonObject["notes"].asString)
        // The receipt's actions come from the queue's failure state, a different source from the error text.
        compose.awaitText("Retry sync")
        compose.awaitText("Discard")
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Discard", substring = false).assertExists()
        compose.onNode(hasText("Notes") and hasSetTextAction())
            .assert(hasText("Cramps all evening", substring = true))
        // The editor is still open with Save offered. Scroll first: the button sits at the very
        // bottom edge of the 1080dp frame once the reason renders, so a few pixels of late layout
        // hid it in full-suite runs and failed an assertion that is about the editor, not the scroll.
        compose.onNodeWithText("Save day").performScrollTo().assertIsDisplayed()
    }
    /** The day is corrected before its first save has sent: only the newer content goes out. */
    @Test fun anUnsentDayIsChangedInPlaceAndOnlyTheNewerContentIsSent() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vault)
        render(repo)
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.awaitText("Log a day · Symptoms")
        compose.onNodeWithContentDescription("Keep this day private").performScrollTo().performClick()
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("First")
        saveDay()
        compose.awaitText(OFFLINE_RECEIPT)
        val first = queue(repo).single()

        // Another chip is another blank editor: the unsent save comes back with its own fields.
        compose.onNodeWithText("Bleeding", substring = false).performScrollTo().performClick()
        compose.awaitText(CYCLE_DAY_EDIT_UNSENT)
        fun changeNotes(from: String, to: String) {
            compose.waitUntilShowing(20_000) {
                compose.onAllNodes(hasText("Notes") and hasSetTextAction() and hasText(from, substring = true)).fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNode(hasText("Notes") and hasSetTextAction()).performScrollTo().performTextReplacement(to)
            val before = queue(repo).single().idempotencyKey
            saveDay()
            compose.waitUntilShowing(20_000) { queue(repo).single().idempotencyKey != before }
        }
        compose.onNodeWithText(CYCLE_DAY_EDIT_UNSENT).performScrollTo().performClick()
        changeNotes("First", "Second")
        // Still unsent, still open: the editor goes on with the save that took its place.
        changeNotes("Second", "Third")
        val waiting = queue(repo).single()
        assertTrue(waiting.idempotencyKey != first.idempotencyKey)

        val posts = java.util.concurrent.CopyOnWriteArrayList<String>()
        api.onMethodResponse("$base/cycle-logs", "POST") { request ->
            posts += request.body.readUtf8()
            MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json").setBody(
                """{"id":"c2","member_id":"mem-1","logged_on":"$today","symptoms":[],"notes":"Third",""" +
                    """"exclude_from_processing":false,"updated_at":"r1"}""")
        }
        OfflineState.markOnline()
        runBlocking { drainOfflineQueue(repo) { error("Nothing was refused") } }
        val sent = JsonParser.parseString(posts.single()).asJsonObject
        assertEquals("Third", sent["notes"].asString)
        assertEquals(false, sent["exclude_from_processing"].asBoolean)
        assertTrue("made against no saved day, like the first", sent["expected_updated_at"]?.isJsonNull != false)
    }

    /** The unsent save goes out while it is being changed: what was typed stays and replaces that
     *  day, and a privacy the person had switched off on a private day stays off. */
    @Test fun whatWasTypedOverAnUnsentSaveSurvivesItsSending() {
        fun day(flow: String, notes: String, private: Boolean, revision: String) =
            """[{"id":"c2","member_id":"mem-1","logged_on":"$today","flow":"$flow","symptoms":[],"notes":"$notes",""" +
                """"exclude_from_processing":$private,"updated_at":"$revision"}]"""
        api.on("$base/members", members)
        api.on("$base/cycle-logs", day("light", "Before", true, "r1"))
        api.on("$base/events", "[]")
        api.on("$base/pregnancies", "[]")
        api.on("$base/usage", """{"default_private":true}""")
        api.on("$base/cycle-preference",
            """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""")
        val posts = java.util.concurrent.CopyOnWriteArrayList<String>()
        api.onMethodResponse("$base/cycle-logs", "POST") { request ->
            posts += request.body.readUtf8()
            MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json")
                .setBody(day("heavy", "Unsent", false, "r2").removePrefix("[").removeSuffix("]"))
        }
        val repo = api.repository(vault)
        runBlocking {
            repo.offlineQueue()!!.enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite("unsent-day", "cycle_log", FAMILY_ID, "cycle-logs",
                """{"member_id":"mem-1","logged_on":"$today","flow":"heavy","symptoms":[],"notes":"Unsent","exclude_from_processing":false,"expected_updated_at":"r1"}""",
                System.currentTimeMillis()))
        }
        render(repo)
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.awaitText(CYCLE_DAY_EDIT_UNSENT)
        compose.onNodeWithText(CYCLE_DAY_EDIT_UNSENT).performScrollTo().performClick()
        val notes = hasText("Notes") and hasSetTextAction()
        compose.waitUntilShowing(20_000) { compose.onAllNodes(notes and hasText("Unsent", substring = true)).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(notes).performScrollTo().performTextReplacement("Typed")

        api.on("$base/cycle-logs", day("heavy", "Unsent", false, "r2"))
        runBlocking { drainOfflineQueue(repo) { error("Nothing was refused") } }
        // "Clear this day" is back: the editor shows the saved day again.
        compose.waitUntilShowing(20_000) { compose.onAllNodes(hasText("Clear this day")).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(notes).assert(hasText("Typed", substring = true))
        compose.waitUntilShowing(20_000) { compose.onAllNodes(hasText("Update day") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        compose.waitUntilShowing(20_000) { posts.size == 2 }
        val sent = JsonParser.parseString(posts[1]).asJsonObject
        assertEquals("Typed", sent["notes"].asString)
        assertEquals("heavy", sent["flow"].asString)
        assertEquals(false, sent["exclude_from_processing"].asBoolean)
        assertEquals("r2", sent["expected_updated_at"].asString)
    }

    /** An offline save of a new day that is later sent: the editor, still open, takes the day's
     *  new revision from the next read, so its next save replaces that day instead of being
     *  refused as changed on another device. */
    @Test fun aSentOfflineDayLendsTheOpenEditorItsNewRevision() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vault)
        render(repo)

        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.awaitText("Log a day · Symptoms")
        compose.onNodeWithContentDescription("Keep this day private").performScrollTo().performClick()
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("First")
        saveDay()
        compose.awaitText(OFFLINE_RECEIPT)

        val saved = """{"id":"c2","member_id":"mem-1","logged_on":"$today","symptoms":[],"notes":"First",""" +
            """"exclude_from_processing":false,"updated_at":"2026-09-07T08:00:00.000001Z"}"""
        api.on("$base/members", members)
        api.on("$base/cycle-logs", "[${logs.removePrefix("[").removeSuffix("]")},$saved]")
        api.on("$base/events", "[]")
        api.on("$base/pregnancies", "[]")
        api.on("$base/usage", """{"default_private":true}""")
        api.on(
            "$base/cycle-preference",
            """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""",
        )
        val posts = java.util.concurrent.CopyOnWriteArrayList<String>()
        api.onMethodResponse("$base/cycle-logs", "POST") { request ->
            posts += request.body.readUtf8()
            MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json").setBody(saved)
        }
        OfflineState.markOnline()
        runBlocking { drainOfflineQueue(repo) { error("Nothing was refused") } }
        assertEquals(1, posts.size)
        // The stored day is what the editor still shows: Keep private was switched off.
        assertEquals(false, JsonParser.parseString(posts[0]).asJsonObject["exclude_from_processing"].asBoolean)
        // The sent day is read again (the editor's new revision comes from that read).
        compose.waitUntilShowing(20_000) { api.requests.any { it.startsWith("GET ") && it.contains("cycle-logs") } }
        compose.settleFakeApi()
        compose.waitForIdle()

        // Sent: the editor offers to update the day as saved.
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasText("Update day") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        compose.waitUntilShowing(20_000) { posts.size == 2 }
        assertEquals(
            "2026-09-07T08:00:00.000001Z",
            JsonParser.parseString(posts[1]).asJsonObject["expected_updated_at"].asString,
        )
    }
}
