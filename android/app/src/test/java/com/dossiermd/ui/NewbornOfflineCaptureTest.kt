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
 * The 3 a.m. feed is the canonical offline capture: a tap made with no
 * network is saved on the device, said so where the parent is looking, and — the half that used to
 * be missing everywhere — shown in the day's own list so the feed that was just logged is visibly
 * there. Before this, `NewbornScreen` called `repo.api.createNewbornLog` directly, so the same tap
 * raised "Couldn't save this entry" and left nothing behind.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class NewbornOfflineCaptureTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val clock = Instant.parse("2026-08-30T02:40:00Z").toEpochMilli()

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi().strict()
        // The rule's folder exists only once the rule has run, so the vault is built here, never
        // in a field initialiser (that reads `temp.root` at construction and throws).
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 5 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS,
            """[{"id":"mem-1","display_name":"Theo Ellison","is_self":true,"birth_date":"2026-08-01"}]""")
        vault.write("user-1", FAMILY_ID, VaultDatasets.NEWBORN_LOGS, "[]")
        OfflineState.markOffline(1_788_851_100_000L)
    }

    @After fun teardown() {
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            OfflineState.markOnline(); api.stop(); ActivePerson.memberId = null
        }
    }

    private fun open(): com.dossiermd.data.DossierMDRepository {
        val repo = api.repository(vault)
        compose.renderScreen { NewbornScreen(repo, testSession(), nowMillis = { clock }) }
        compose.awaitText("Since last feed")
        return repo
    }

    @Test fun offlineBottleFeedIsQueuedWithItsReceiptAndCountsInTodaysList() {
        val repo = open()
        compose.onNodeWithText("Feed", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Bottle", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Volume (ml)").performTextInput("90")
        compose.onNodeWithText("Log", substring = false).performClick()

        // The editor closes on a receipt, and the receipt is said in place, not only as a toast.
        compose.awaitText(OFFLINE_RECEIPT)
        compose.onAllNodes(isDialog()).fetchSemanticsNodes().let {
            assertTrue("the bottle editor stayed open after a receipt", it.isEmpty())
        }

        // Durable, keyed, and nothing reached the wire.
        val queued = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertEquals("newborn_log", queued.kind)
        assertEquals("newborn-logs", queued.pathSuffix)
        assertEquals("POST", queued.method)
        assertTrue(queued.idempotencyKey, queued.idempotencyKey.matches(Regex("[0-9a-f-]{36}")))
        val body = JsonParser.parseString(queued.bodyJson).asJsonObject
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals("bottle", body["kind"].asString)
        assertEquals(90.0, body["volume_ml"].asDouble, 0.0)
        assertEquals("2026-08-30T02:40:00Z", body["started_at"].asString)
        assertEquals(body["started_at"], body["ended_at"])
        assertTrue("a known-offline capture reached the network: ${api.requests}", api.requests.isEmpty())

        // …and it is visible where it was captured: in the day's list, tagged, counted by the
        // day summary and by the feed gap.
        compose.shows("Bottle · 90 ml")
        assertTrue("the captured feed carries no queued tag", compose.countOf("Queued") > 0)
        compose.onNode(hasText("1", substring = false) and hasAnySibling(hasText("Feeds today"))).assertExists()
        compose.onNode(hasText("90 ml", substring = false) and hasAnySibling(hasText("Bottle today"))).assertExists()
        compose.shows("0 m ago")
        compose.capture("newborn-offline-queued-feed")
    }

    @Test fun aQueuedEntryOffersNoDeleteBecauseThereIsNothingOnTheServerToDelete() {
        open()
        compose.onNodeWithText("Nappy", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Wet", substring = false).performScrollTo().performClick()
        compose.awaitText(OFFLINE_RECEIPT)
        // The receipt and the queued row are two recompositions; wait for the row itself.
        compose.awaitText("Nappy · Wet")
        compose.onAllNodesWithContentDescription("Remove entry").fetchSemanticsNodes().let {
            assertTrue("a queued row offered a server delete", it.isEmpty())
        }
    }
}
