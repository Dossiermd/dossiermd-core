package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.EpisodeCreate
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import javax.crypto.spec.SecretKeySpec

/**
 * The episode logger's capture contract: it queues offline with an in-place receipt and shows the
 * captured episode in the list, it keeps the draft when the server rejects it, a double tap saves
 * once, and the start time it sends is the clock time the user typed — not that wall clock
 * relabelled as UTC.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class EpisodeCaptureWorkflowTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()

    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val session = testSession()
    private val day = LocalDate.of(2026, 9, 7)
    private val members = """[{"id":"mem-1","display_name":"Robert Ellison","user_id":"user-1","is_self":true}]"""
    private val synced = EpisodeOut("srv-1", "mem-1", "2026-09-01T08:00:00Z", "2026-09-01T11:00:00Z", "headache", 3)

    @Before fun setup() {
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        // Rendering zone pinned: the row's start time and the serialised timestamp are both read
        // in the account timezone, and a golden must not move with the machine's.
        DateFormatPrefs.timeZone = "Europe/London"
        api = FakeApi()
            .on("$base/members", members)
            .on("$base/episodes", gson.toJson(listOf(synced)))
            .on("$base/sleep-entries", "[]")
            .on("$base/measurements", "[]")
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, members)
        vault.write("user-1", FAMILY_ID, VaultDatasets.EPISODES, gson.toJson(listOf(synced)))
        vault.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "[]")
    }

    @After fun teardown() {
        OfflineState.markOnline()
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        DateFormatPrefs.timeZone = null
        DateFormatPrefs.timeStyle = "auto"
    }

    private fun render(
        repo: com.dossiermd.data.DossierMDRepository,
        theme: ThemeMode = ThemeMode.LIGHT,
        scale: Float = 1f,
    ) {
        compose.renderScreen(theme = theme, fontScale = scale) {
            EpisodesScreen(repo, session, preselectMemberId = "mem-1", todayDate = day)
        }
        compose.awaitText("Headache")
    }

    private fun openLogger() {
        // The action sits in the screen header's pinned `below` slot, not the scrolling body.
        compose.onNodeWithText("Log episode", substring = false).performClick()
        compose.awaitText("A bounded event")
    }

    private fun inForm(label: String) =
        compose.onNode(hasText(label, substring = false) and hasAnyAncestor(isDialog()))

    private fun inOngoingCard(label: String) = compose.onNode(
        hasText(label, substring = false) and hasAnyAncestor(hasTestTag("episodes-ongoing-card")),
    )

    private fun queuedEpisode(startedAt: String, kind: String = "migraine") = OfflineQueue.PendingWrite(
        idempotencyKey = "11111111-2222-3333-4444-555555555555",
        kind = "episode",
        familyId = FAMILY_ID,
        pathSuffix = "episodes",
        bodyJson = gson.toJson(
            EpisodeCreate(member_id = "mem-1", started_at = startedAt, kind = kind, severity = 7),
        ),
        capturedAtEpochMs = 1_788_851_100_000L,
    )

    // --- The capture contract -------------------------------------------------------------

    @Test fun offlineSaveQueuesTheEpisodeWithAReceiptAndLeavesTheNetworkAlone() {
        val repo = api.signedInRepository(vault)
        OfflineState.markOffline(1_788_851_100_000L)
        render(repo)
        openLogger()
        inForm("Ongoing").performClick()
        inForm("Save").performClick()
        compose.awaitText(OFFLINE_RECEIPT)

        val queued = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertEquals("episode", queued.kind)
        Assert.assertEquals("episodes", queued.pathSuffix)
        Assert.assertEquals("POST", queued.method)
        Assert.assertTrue(
            queued.idempotencyKey,
            queued.idempotencyKey.matches(Regex("[0-9a-f]{8}-[0-9a-f-]{27}")),
        )
        Assert.assertEquals(
            "mem-1",
            gson.fromJson(queued.bodyJson, EpisodeCreate::class.java).member_id,
        )
        Assert.assertTrue("a known-offline capture reached the wire: ${api.requests}", api.requests.isEmpty())
        // The form closed on the capture, and the captured episode is in the list, tagged.
        // Scoped to the ongoing card: once two kinds are present the filter chips carry the same
        // words, so an unscoped match would be ambiguous rather than wrong.
        compose.onNode(isDialog()).assertDoesNotExist()
        inOngoingCard("Migraine").assertExists()
        inOngoingCard("Queued").assertExists()
    }

    @Test fun aQueuedEpisodeRidesTheListWithoutAnEndOrDeleteAffordance() {
        val repo = api.signedInRepository(vault)
        runBlocking { repo.offlineQueue()!!.enqueue(queuedEpisode("2026-09-06T09:15:00+01:00")) }
        OfflineState.markOffline(1_788_851_100_000L)
        render(repo)
        compose.awaitText("severity 7/10")
        inOngoingCard("Migraine").assertExists()
        inOngoingCard("Queued").assertExists()
        // No server id yet: it can be neither ended nor deleted from here.
        compose.onNodeWithText("End now", substring = false).assertDoesNotExist()
        compose.onAllNodesWithContentDescription("Delete migraine", substring = true).assertCountEquals(0)
        compose.waitForIdle()
        compose.capture("episodes-queued-offline")
    }

    @Test fun aQueuedEpisodeRemainsLegibleEnlargedInTheDark() {
        val repo = api.signedInRepository(vault)
        runBlocking { repo.offlineQueue()!!.enqueue(queuedEpisode("2026-09-06T09:15:00+01:00")) }
        OfflineState.markOffline(1_788_851_100_000L)
        render(repo, theme = ThemeMode.DARK, scale = 2f)
        compose.awaitText("severity 7/10")
        inOngoingCard("Queued").assertExists()
        compose.waitForIdle()
        compose.capture("episodes-queued-offline-dark-large")
    }

    @Test fun aRejectedEpisodeKeepsTheFormOpenWithItsDraftAndQueuesNothing() {
        val repo = api.signedInRepository(vault)
        api.onMethod("$base/episodes", "POST", """{"detail":"severity must be 0-10"}""", 422)
        render(repo)
        openLogger()
        inForm("Ongoing").performClick()
        inForm("Save").performClick()
        compose.awaitText("severity must be 0-10")

        // The capture closes the form promptly; a persistent refusal exposes the original draft.
        compose.onNode(isDialog()).assertDoesNotExist()
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertEquals(422, refused.failureStatus)
        Assert.assertFalse(refused.willReplay)
        compose.awaitText("Retry sync") // RefusedEntryActions reads its queue row off the main thread first.
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Discard", substring = false).assertExists()
        compose.onNodeWithText("Review episode").performScrollTo().performClick()
        inForm("Ongoing").assertIsSelected()
        Assert.assertEquals(1, api.requestBodies.count { it.first == "POST" && it.second == "$base/episodes" })

        // The draft survived the rejection: retrying sends byte-identical content.
        api.onMethod("$base/episodes", "POST", gson.toJson(synced), 201)
        inForm("Save").performClick()
        // The form closes before the send, so wait for that too.
        compose.waitUntil(20_000) {
            compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() &&
                api.requestBodies.count { it.first == "POST" && it.second == "$base/episodes" } == 2
        }
        val posts = api.requestBodies.filter { it.first == "POST" && it.second == "$base/episodes" }
        Assert.assertEquals(2, posts.size)
        Assert.assertEquals(posts[0].third, posts[1].third)
    }

    @Test fun twoTapsOnSaveLogOneEpisode() {
        val repo = api.signedInRepository(vault)
        api.onMethod("$base/episodes", "POST", gson.toJson(synced), 201, bodyDelayMs = 1_200L)
        render(repo)
        openLogger()
        inForm("Ongoing").performClick()
        // Both taps land in the same frame, before any recomposition: only a synchronous guard
        // can reject the second one.
        val save = inForm("Save").fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        compose.runOnIdle { save(); save() }
        compose.awaitText(CAPTURE_RECEIPT)
        compose.onNode(isDialog()).assertDoesNotExist()
        val capture = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertTrue(capture.willReplay)
        compose.waitUntil(20_000) { api.requestBodies.count { it.first == "POST" && it.second == "$base/episodes" } == 1 }
        Assert.assertEquals(listOf(capture.idempotencyKey), api.requestIdempotencyKeys.filter { it.first == "$base/episodes" }.map { it.second })
    }

    @Test fun theStartTimeSentIsTheClockTimeThatWasTyped() {
        val repo = api.signedInRepository(vault)
        api.onMethod("$base/episodes", "POST", gson.toJson(synced), 201)
        render(repo)
        openLogger()
        inForm("Ongoing").performClick()
        inForm("Save").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/episodes" } }

        val body = gson.fromJson(
            api.requestBodies.last { it.first == "POST" && it.second == "$base/episodes" }.third,
            EpisodeCreate::class.java,
        )
        // A naive "2026-09-07T23:30:00" does not parse here — and the server would have stored it
        // as that clock time in UTC.
        //
        // The date assertion below is now EXACT rather than latently flaky. The screen's date
        // default used to be `LocalDate.now()` (the device zone) while this asserts the London
        // date, so in the 23:00–00:00 UTC hour — when London is already on the next day — the two
        // disagreed and the test would have failed on timing alone. Now both sides
        // derive from the account zone, so they agree at every instant.
        val started = OffsetDateTime.parse(body.started_at)
        val london = ZoneId.of("Europe/London")
        Assert.assertEquals(london.rules.getOffset(started.toInstant()), started.offset)
        Assert.assertEquals(LocalDate.now(london), started.toLocalDate())
    }

    // --- The serialisation twin (pure) ----------------------------------------------------

    @Test fun aTypedEpisodeSerialisesInTheUsersOwnZone() {
        val (started, ended) = episodeWindow("2026-09-07", "23:30", 3.0, ZoneId.of("Europe/Athens"))
        Assert.assertEquals("2026-09-07T23:30+03:00", started)
        Assert.assertEquals("2026-09-08T02:30+03:00", ended)
        // Read back the way every episode surface reads it: the same clock time, the same day.
        DateFormatPrefs.timeZone = "Europe/Athens"
        DateFormatPrefs.timeStyle = "h24"
        Assert.assertEquals(
            "2026-09-07",
            episodeDay(EpisodeOut("e", "mem-1", started, kind = "migraine")),
        )
        Assert.assertTrue(fmtInstant(measuredMillis(started)).contains("23:30"))
    }

    @Test fun anOngoingEpisodeHasNoEndAndADurationIsElapsedTime() {
        val zone = ZoneId.of("Europe/London")
        Assert.assertNull(episodeWindow("2026-09-07", "09:15", null, zone).second)
        Assert.assertNull(episodeWindow("2026-09-07", "09:15", 0.0, zone).second)
        // Across the autumn clock change: 2 h logged at 01:30 BST ends at 02:30 GMT, still 2 h.
        val (start, end) = episodeWindow("2026-10-25", "01:30", 2.0, zone)
        Assert.assertEquals("2026-10-25T01:30+01:00", start)
        Assert.assertEquals("2026-10-25T02:30Z", end)
    }

    @Test fun aTypedDurationKeepsEveryMinute() {
        Assert.assertEquals("2026-06-22T08:00Z" to "2026-06-22T16:12Z", episodeWindow("2026-06-22", "08:00", 8.2, ZoneId.of("UTC")))
    }

    @Test fun aDoseChangeIsStampedAtMiddayOrNowWhenMiddayIsStillToCome() {
        val auckland = ZoneId.of("Pacific/Auckland")
        fun start(now: String, zone: ZoneId = auckland) = doseChangeStart("2026-12-07", java.time.Instant.parse(now), zone)
        Assert.assertEquals("2026-12-07T12:00+13:00", start("2026-12-20T00:00:00Z"))
        Assert.assertEquals("2026-12-07T12:00-10:00", start("2026-12-20T00:00:00Z", ZoneId.of("Pacific/Honolulu")))
        Assert.assertEquals("2026-12-07T09:30+13:00", start("2026-12-06T20:30:00Z"))
        Assert.assertEquals("2026-12-07T12:00+13:00", start("2026-12-07T01:00:00Z"))
    }

    @Test fun aQueuedWriteRendersAsTheRowTheSyncedListWouldBuild() {
        val write = queuedEpisode("2026-09-06T09:15:00+01:00")
        val queued = queuedEpisodes(listOf(write), FAMILY_ID, "mem-1").single()
        val row = queuedEpisodeOut(queued)
        Assert.assertEquals("queued:${write.idempotencyKey}", row.id)
        Assert.assertEquals("2026-09-06T09:15:00+01:00", row.started_at)
        Assert.assertEquals("migraine", row.kind)
        Assert.assertEquals(7, row.severity)
        Assert.assertNull(row.ended_at)
        Assert.assertEquals("Queued", queued.statusLabel)
    }
}
