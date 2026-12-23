package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.JsonParser
import java.time.Instant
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
 * A contraction timed in a hospital car park is exactly the write that must not depend on a
 * network: the stopped interval is captured on the device, said so in the card, and counted by the
 * 5-1-1 summary straight away. A server refusal parks the durable capture outside those analytics,
 * with the recorded times intact and visible review/retry/discard actions.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PregnancyOfflineCaptureTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val base = "families/$FAMILY_ID"
    private var clock = Instant.parse("2026-08-30T12:00:00Z").toEpochMilli()
    private val members = """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]"""
    private val pregnancy =
        """[{"id":"preg-1","member_id":"mem-1","last_period_date":"2026-03-12","started_on":"2026-03-12","active":true}]"""

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        // Built here, not in a field initialiser: the rule's folder does not exist at construction.
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, members)
        vault.write("user-1", FAMILY_ID, VaultDatasets.PREGNANCIES, pregnancy)
        vault.write("user-1", FAMILY_ID, VaultDatasets.PREGNANCY_LOGS, "[]")
        api.on("$base/members", members)
        api.on("$base/pregnancies", pregnancy)
        api.on("$base/pregnancy-logs", "[]")
    }

    @After fun cleanup() { OfflineState.markOnline(); api.stop(); ActivePerson.memberId = null }

    private fun open(): com.dossiermd.data.DossierMDRepository {
        val repo = api.signedInRepository(vault)
        compose.renderScreen(heightDp = 900) {
            PregnancyScreen(repo, testSession(), currentDay = "2026-08-30", nowMillis = { clock })
        }
        compose.awaitText("Start a contraction")
        return repo
    }

    private fun timeOneContraction() {
        compose.onNodeWithText("Start a contraction", substring = false).performScrollTo().performClick()
        clock += 60_000
        compose.onNodeWithText("Stop", substring = false).performScrollTo().performClick()
    }

    @Test fun offlineContractionIsQueuedWithItsReceiptAndCountedBy511() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = open()
        timeOneContraction()
        compose.awaitText(OFFLINE_RECEIPT)

        val queued = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals("pregnancy_log", queued.kind)
        assertEquals("pregnancy-logs", queued.pathSuffix)
        assertEquals("POST", queued.method)
        assertTrue(queued.idempotencyKey, queued.idempotencyKey.matches(Regex("[0-9a-f-]{36}")))
        val body = JsonParser.parseString(queued.bodyJson).asJsonObject
        assertEquals("preg-1", body["pregnancy_id"].asString)
        assertEquals("contraction", body["kind"].asString)
        assertEquals("2026-08-30T12:00:00Z", body["started_at"].asString)
        assertEquals("2026-08-30T12:01:00Z", body["ended_at"].asString)
        assertTrue("a known-offline capture reached the network: ${api.requests}", api.requests.isEmpty())

        // Merged into the same list the cards read: the summary counts it and the row is tagged.
        compose.awaitText("1 within 2h of the latest contraction")
        compose.onNodeWithText("⏱ Contraction", substring = false).performScrollTo().assertExists()
        assertTrue("the captured contraction carries no queued tag", compose.countOf("Queued") > 0)
        compose.onAllNodesWithContentDescription("Delete log").fetchSemanticsNodes().let {
            assertTrue("a queued row offered a server delete", it.isEmpty())
        }
        compose.capture("pregnancy-offline-queued-contraction")
    }

    @Test fun aRefusedContractionKeepsTheRecordedTimesAndQueuesNothing() {
        api.onMethod("$base/pregnancy-logs", "POST", """{"detail":"ended_at before started_at"}""", 422)
        val repo = open()
        timeOneContraction()
        compose.awaitText("ended_at before started_at")
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals(422, refused.failureStatus)
        assertTrue(!refused.willReplay)
        val body = JsonParser.parseString(refused.bodyJson).asJsonObject
        assertEquals("2026-08-30T12:00:00Z", body["started_at"].asString)
        assertEquals("2026-08-30T12:01:00Z", body["ended_at"].asString)
        compose.onNodeWithText("Recorded duration: 1:00").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Review session").performScrollTo().assertIsEnabled()
        compose.awaitText("Retry sync") // RefusedEntryActions reads its queue row off the main thread first.
        compose.onNodeWithText("Retry sync").performScrollTo().assertIsEnabled()
        compose.onNodeWithText("Discard", substring = false).performScrollTo().assertIsEnabled()
        assertEquals(
            listOf("$base/pregnancy-logs"),
            api.requestBodies.filter { it.first == "POST" }.map { it.second },
        )
    }

    // TWIN: iOS PatientFormattingDisplayTests pregnancy Clear -> Save regressions.
    @Test fun clearingTheReviewStartTimeBlocksSaveWithoutReplacingTheCapture() = clearReviewTime("Started time")
    @Test fun clearingTheReviewEndTimeBlocksSaveWithoutReplacingTheCapture() = clearReviewTime("Ended time")

    private fun clearReviewTime(label: String) {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "UTC"))
        try {
            api.onMethod("$base/pregnancy-logs", "POST", """{"detail":"Review this session"}""", 422)
            val repo = open()
            timeOneContraction()
            compose.awaitText("Review this session")
            val original = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
            compose.onNodeWithText("Review session").performScrollTo().performClick()
            compose.onNodeWithText("Save session").assertIsEnabled()
            compose.onNodeWithContentDescription("$label picker").performClick()
            compose.onNodeWithText("Clear", substring = false).performClick()
            compose.onNodeWithContentDescription("$label picker").assert(
                SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, "No time"),
            )
            compose.onNodeWithText("Save session").assertIsNotEnabled().tapEvenIfDisabled()
            compose.runOnIdle {
                assertEquals(1, api.requestBodies.count { it.first == "POST" })
                assertEquals(original, runBlocking { repo.offlineQueue()!!.snapshot() }.single())
            }
        } finally { DateFormatPrefs.clear() }
    }
}
