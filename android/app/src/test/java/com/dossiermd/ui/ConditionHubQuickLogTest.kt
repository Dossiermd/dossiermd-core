package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import java.io.IOException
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

/**
 * The condition hub's three quick-logs — daily check-in, active-stand test and the one-tap
 * "I had one now" episode.
 *
 * All three were `runCatching { repo.api.<create> }` with the dialog closed BEFORE the call, so an
 * offline tap or a 422 threw the entry away while telling the user it had been logged. These are
 * the trigger-finder's daily inputs — the flows someone logs from bed with no signal — so this
 * pins the whole contract:
 *
 * 1. the write goes through the queued wrapper ([DossierMDRepository.logCheckin] / `logStandTest` /
 *    `logEpisode`), so a transport failure is CAPTURED in the durable queue with an idempotency key
 *    rather than lost;
 * 2. the confirmation is said in place — [OFFLINE_RECEIPT] where the user is looking, never only a
 *    system toast — and the captured entry is merged into the hub's own list with its Queued tag;
 * 3. an HTTP rejection keeps the page open with the error and the typed values intact, and queues
 *    nothing (validation must surface at capture time, not at replay);
 * 4. the bodies posted when online are unchanged by any of the above.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ConditionHubQuickLogTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()

    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private val session = testSession()
    private val recordId = "rec-pots"

    /** Body copy of the stand-test panel — rendered only once this record resolved to the POTS
     *  hub, and not passed through the uppercasing section label. */
    private val STAND_PANEL_INTRO = "The heart-rate rise from lying to standing"

    /** The pinned capture time (the same instant the offline tests go offline at). */
    private val CAPTURED_AT = "2026-09-08T07:05:00Z"

    private val member = MemberDto("mem-1", "Robert Ellison", is_self = true)
    private val record = RecordOut(
        recordId, "mem-1", "condition",
        occurred_on = "2023-05-01", title = "Postural orthostatic tachycardia (POTS)",
    )

    /** The POTS pack: one scale field and one toggle, so the check-in page renders both kinds. */
    private val packCatalog = """
        {"packs":[{"key":"pots","label":"POTS","symptom_kinds":["pots_flare"],
        "checkin_fields":[{"key":"stress","label":"Stress","kind":"scale"},
        {"key":"heat","label":"Heat exposure","kind":"toggle"}],
        "features":[],"lag_days":[1],"min_attacks":8,"analysis_mode":"case_crossover",
        "disclaimer":"Associations only, never a cause."}]}
    """.trimIndent()

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        api = FakeApi().strict()
            .onMethod("$base/stand-tests", "GET", "[]")
            .onMethod("$base/daily-checkins", "GET", "[]")
            .on("$base/records", gson.toJson(listOf(record)))
            .on("$base/members", gson.toJson(listOf(member)))
            .on("$base/members/mem-1", gson.toJson(member))
            .on("$base/measurements", "[]")
            .on("$base/supplements", "[]")
            .on("$base/documents", "[]")
            .on("$base/episodes", "[]")
            .on("$base/events", "[]")
            .on("$base/condition-pack-catalog", packCatalog)
            .on(
                "$base/members/mem-1/trigger-analysis",
                """{"pack":"pots","status":"locked","attacks_logged":0,"attacks_needed":8,"window_days":180,"findings":[]}""",
            )
            .on("$base/members/mem-1/orthostatic-summary", """{"count":0,"threshold":30,"trend":[]}""")
    }

    @After fun teardown() {
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
            OfflineState.markOnline()
            ActivePerson.memberId = null
        }
    }

    // --- harness ---------------------------------------------------------------------------

    private fun vault(): OfflineVault {
        val v = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        v.setActiveScope("user-1", FAMILY_ID)
        v.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, gson.toJson(listOf(member)))
        v.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, """{"complete":true,"rows":${gson.toJson(listOf(record))}}""")
        v.write("user-1", FAMILY_ID, VaultDatasets.EPISODES, "[]")
        v.write("user-1", FAMILY_ID, VaultDatasets.MEASUREMENTS, "[]")
        v.write("user-1", FAMILY_ID, VaultDatasets.EVENTS, "[]")
        v.write("user-1", FAMILY_ID, VaultDatasets.SUPPLEMENTS, "[]")
        return v
    }

    private fun render(
        repo: DossierMDRepository,
        theme: ThemeMode = ThemeMode.LIGHT,
        scale: Float = 1f,
    ) {
        compose.renderScreen(theme = theme, fontScale = scale) {
            // A queued capture shows its own time, so the goldens need a fixed one.
            // "all": the episodes card's window must hold the pinned CAPTURED_AT on any date.
            HubTestPanels(
                repo, session, recordId = recordId, captureInstant = { CAPTURED_AT },
                window = TimeRangeSel("all"),
            )
        }
        // Readiness = the hub resolved this record to the POTS dashboard, so its panels are up.
        // (Section-card titles go through SectionLabel, which uppercases — wait on body copy.)
        compose.awaitText(STAND_PANEL_INTRO)
    }

    /** A node inside the entry page's own window ([com.dossiermd.ui.design.FullPageForm]). */
    private fun inPage(text: String) =
        compose.onNode(hasText(text, substring = true) and hasAnyAncestor(isDialog()))

    private fun field(label: String) =
        compose.onNode(hasText(label, substring = true) and hasSetTextAction() and hasAnyAncestor(isDialog()))

    private fun tapInPage(label: String) =
        compose.onNode(hasText(label, substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performClick()

    /** The person slot resolves from its own `/members/{id}` read, so wait for it before a
     *  capture or an assertion rather than racing the page open. */
    private fun awaitPersonSlot() = compose.waitUntil(10_000) {
        compose.onAllNodesWithContentDescription("Recording for Robert Ellison")
            .fetchSemanticsNodes().isNotEmpty()
    }

    private fun openStandTest() {
        compose.onNodeWithText("Log a test").performScrollTo().performClick()
        compose.awaitText("Resting (lying) heart rate")
    }

    private fun fillStandTest() {
        field("Resting (lying) heart rate").performTextInput("64")
        field("1 min").performTextInput("104")
        // The IME delivers on its own pass, so settle before asserting or capturing — a capture
        // taken a frame early records an empty field and a disabled action.
        compose.waitUntil(10_000) { compose.countOf("104") > 0 }
    }

    private fun openCheckin() {
        // The check-in needs the server-held pack (its fields), so its button appears only once
        // the catalog read lands — unlike the one-tap capture, which the bundled hub can name.
        compose.awaitText("Check in")
        compose.onNodeWithText("Check in").performScrollTo().performClick()
        compose.awaitText("Today's check-in")
    }

    private fun answerStress() {
        compose.onNode(hasText("3", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasText("3", substring = false) and isSelected())
                .fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun bodiesFor(path: String) =
        api.requestBodies.filter { it.first == "POST" && it.second == "$base/$path" }

    private fun queueSize(repo: DossierMDRepository) =
        runBlocking { repo.offlineQueue()!!.snapshot() }.size

    // --- offline capture -------------------------------------------------------------------

    @Test fun knownOfflineStandTestIsCapturedWithAKeyAndConfirmedWhereTheUserIsLooking() {
        val repo = api.signedInRepository(vault())
        OfflineState.markOffline(1_788_851_100_000L)
        render(repo)

        openStandTest()
        fillStandTest()
        tapInPage("Save test")

        compose.awaitText(OFFLINE_RECEIPT)
        compose.onNode(isDialog()).assertDoesNotExist()
        // Merged into the panel it was logged from, tagged, not hidden in a separate tray.
        compose.onNodeWithText("Queued").assertExists()

        val queued = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals("stand_test", queued.kind)
        assertEquals("stand-tests", queued.pathSuffix)
        assertTrue(queued.idempotencyKey, queued.idempotencyKey.isNotBlank())
        val body = JsonParser.parseString(queued.bodyJson).asJsonObject
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals(64, body["supine_hr"].asInt)
        assertEquals(CAPTURED_AT, body["taken_at"].asString)
        assertTrue("a known-offline write reached the network: ${api.requests}", api.requests.isEmpty())
        compose.capture("condition-hub-stand-test-queued-offline")
    }

    @Test fun knownOfflineOneTapEpisodeIsCapturedAndAppearsInTheHubsEpisodeList() {
        val repo = api.signedInRepository(vault())
        OfflineState.markOffline(1_788_851_100_000L)
        render(repo)

        compose.onNodeWithText("Log pots flare").performScrollTo().performClick()
        compose.awaitText(OFFLINE_RECEIPT)

        val queued = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals("episode", queued.kind)
        assertEquals("episodes", queued.pathSuffix)
        val body = JsonParser.parseString(queued.bodyJson).asJsonObject
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals("pots_flare", body["kind"].asString)
        assertEquals(CAPTURED_AT, body["started_at"].asString)
        // The hub's own Episodes card carries it, tagged, where it was logged.
        compose.awaitText("POTS flare")
        compose.onNodeWithText("Queued").assertExists()
        assertTrue("a known-offline write reached the network: ${api.requests}", api.requests.isEmpty())
        compose.capture("condition-hub-episode-queued-offline")
    }

    @Test fun checkinCapturedWhenTheNetworkDropsWhileThePageIsOpenSaysSoInPlace() {
        val repo = api.signedInRepository(vault())
        render(repo)
        openCheckin()

        // The signal goes between opening the page and saving: the read fixtures already
        // answered, so this isolates the WRITE transport failing.
        val live = repo.rawApi
        repo.rebindApi(
            object : ApiService by live {
                override suspend fun createCheckin(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.CreateReceipt =
                    throw java.net.SocketException("transport unavailable")
            },
        )

        answerStress()
        tapInPage("Save check-in")

        compose.awaitText(CAPTURE_RECEIPT)
        compose.onNode(isDialog()).assertDoesNotExist()

        val queued = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals("checkin", queued.kind)
        assertEquals("daily-checkins", queued.pathSuffix)
        val body = JsonParser.parseString(queued.bodyJson).asJsonObject
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals(3, body["stress"].asInt)
        assertTrue("nothing may be POSTed once the transport failed", bodiesFor("daily-checkins").isEmpty())
        compose.onNodeWithText("Queued").assertExists()
    }

    // --- rejection: stay open, keep the draft, queue nothing -------------------------------

    @Test fun refusedCheckinClosesThePageAndKeepsAnActionableReceipt() {
        api.onMethod("$base/daily-checkins", "POST", """{"detail":"This day has already been recorded."}""", statusCode = 422)
        val repo = api.signedInRepository(vault())
        render(repo)
        openCheckin()
        answerStress()
        tapInPage("Save check-in")

        compose.awaitText("This day has already been recorded.")
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.awaitText("Retry sync") // RefusedEntryActions reads its queue row off the main thread first.
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Discard", substring = false).assertExists()
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals(422, refused.failureStatus)
        assertTrue(!refused.willReplay)
        assertEquals(3, JsonParser.parseString(refused.bodyJson).asJsonObject["stress"].asInt)
    }

    @Test fun refusedStandTestKeepsTheCapturedReadingsAndAnActionableReceipt() {
        api.onMethod("$base/stand-tests", "POST", """{"detail":"Standing heart rate must be 20-250."}""", statusCode = 422)
        val repo = api.signedInRepository(vault())
        render(repo)
        openStandTest()
        fillStandTest()
        tapInPage("Save test")

        compose.awaitText("Standing heart rate must be 20-250.")
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.awaitText("Retry sync")
        compose.onNodeWithText("Retry sync").assertExists()
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals(422, refused.failureStatus)
        assertTrue(!refused.willReplay)
        val body = JsonParser.parseString(refused.bodyJson).asJsonObject
        assertEquals(64, body["supine_hr"].asInt)
        assertEquals(104, body["readings"].asJsonArray[0].asJsonObject["hr"].asInt)
    }

    @Test fun rejectedOneTapEpisodeSaysSoInPlaceInsteadOfNothing() {
        api.onMethod("$base/episodes", "POST", """{"detail":"Severity must be between 0 and 10."}""", statusCode = 422)
        val repo = api.signedInRepository(vault())
        render(repo)

        compose.onNodeWithText("Log pots flare").performScrollTo().performClick()
        compose.awaitText("Severity must be between 0 and 10.")
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals(422, refused.failureStatus)
        assertTrue(!refused.willReplay)
        compose.awaitText("Retry sync")
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Needs review").assertExists()
    }

    // --- a slow save guards against a double submit ----------------------------------------

    @Test fun aSlowCheckinShowsSavingAndDismissesOnlyOnTheReceipt() {
        api.onMethod(
            "$base/daily-checkins", "POST",
            """{"id":"chk-1","member_id":"mem-1","logged_on":"2026-09-18","stress":3,"toggles":{}}""",
            statusCode = 200, bodyDelayMs = 1_200,
        )
        val repo = api.repository()
        render(repo)
        openCheckin()
        answerStress()
        tapInPage("Save check-in")

        compose.awaitText("Saving…")
        inPage("Saving…").assertIsNotEnabled()
        inPage("Today's check-in").assertExists() // not dismissed until the 2xx lands
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        assertEquals(1, bodiesFor("daily-checkins").size)
    }

    // --- online bodies are unchanged -------------------------------------------------------

    @Test fun onlineBodiesAreIdenticalToTheOnesTheHubAlwaysPosted() {
        api.onMethod(
            "$base/daily-checkins", "POST",
            """{"id":"chk-1","member_id":"mem-1","logged_on":"2026-09-18","stress":3,"toggles":{"heat":true}}""",
        )
        api.onMethod(
            "$base/stand-tests", "POST",
            """{"id":"st-1","member_id":"mem-1","taken_at":"2026-09-18T08:15:00Z","supine_hr":64,"readings":[]}""",
        )
        api.onMethod(
            "$base/episodes", "POST",
            """{"id":"ep-1","member_id":"mem-1","started_at":"2026-09-18T08:20:00Z","kind":"pots_flare"}""",
        )
        val repo = api.repository()
        render(repo)

        compose.onNodeWithText("Log pots flare").performScrollTo().performClick()
        compose.waitUntil(10_000) { bodiesFor("episodes").isNotEmpty() }

        openStandTest()
        awaitPersonSlot()
        fillStandTest()
        compose.waitForIdle()
        compose.captureDialog("condition-hub-stand-test-page")
        tapInPage("Save test")
        compose.waitUntil(10_000) { bodiesFor("stand-tests").isNotEmpty() }

        openCheckin()
        awaitPersonSlot()
        answerStress()
        compose.waitForIdle()
        compose.captureDialog("condition-hub-check-in-page")
        tapInPage("Save check-in")
        compose.waitUntil(10_000) { bodiesFor("daily-checkins").isNotEmpty() }

        val episode = JsonParser.parseString(bodiesFor("episodes").single().third).asJsonObject
        assertEquals("mem-1", episode["member_id"].asString)
        assertEquals("pots_flare", episode["kind"].asString)
        assertTrue(episode.has("started_at"))

        val stand = JsonParser.parseString(bodiesFor("stand-tests").single().third).asJsonObject
        assertEquals("mem-1", stand["member_id"].asString)
        assertEquals(64, stand["supine_hr"].asInt)
        assertEquals(1, stand["readings"].asJsonArray.size())
        assertEquals(104, stand["readings"].asJsonArray[0].asJsonObject["hr"].asInt)
        assertEquals(false, stand["salt"].asBoolean)

        val checkin = JsonParser.parseString(bodiesFor("daily-checkins").single().third).asJsonObject
        assertEquals("mem-1", checkin["member_id"].asString)
        assertEquals(3, checkin["stress"].asInt)
        assertEquals(java.time.LocalDate.now().toString(), checkin["logged_on"].asString)
    }

    // --- the person a hub entry is recorded for, and the viewer gate -----------------------

    @Test fun bothEntryPagesNameThePersonTheyAreRecordingFor() {
        val repo = api.repository()
        render(repo)
        openStandTest()
        awaitPersonSlot()
        compose.onNodeWithContentDescription("Close").performClick()
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }

        openCheckin()
        awaitPersonSlot()
    }

    @Test fun aViewerIsOfferedNoneOfTheThreeQuickLogs() {
        val repo = api.repository()
        compose.renderScreen {
            HubTestPanels(repo, testSession(role = "viewer"), recordId = recordId)
        }
        compose.awaitText(STAND_PANEL_INTRO)
        compose.onNodeWithText("Log a test").assertDoesNotExist()
        compose.onNodeWithText("Check in").assertDoesNotExist()
        compose.onNodeWithText("Log pots flare").assertDoesNotExist()
    }
}
