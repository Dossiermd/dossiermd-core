package com.dossiermd.ui

import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.JournalEntryUpsert
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import java.time.LocalDate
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
 * The journal is the day's entry the design frame promises (v3-32 draws a typed note "Queued"):
 * offline the save is CAPTURED as a PUT — the endpoint is a whole-day upsert, so the replay is
 * idempotent — confirmed where the person is looking, and the day reads back from the queue when
 * the screen opens again. A rejected save is not an offline save: the draft and the reason stay.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class JournalOfflineCaptureTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)
    private val session = testSession()
    // The temp folder only exists once the rule has run; built on first use, inside a test. Each
    // vault gets its OWN directory: the two fixtures differ by which datasets are present, so
    // sharing `tmp.root` would let a test that touches both find a journal file in the vault whose
    // whole purpose is not to have one — and the blind-replace guard would silently stop guarding.
    private val vault by lazy {
        OfflineVault(tmp.newFolder("vault-with-journal")) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { v ->
            v.setActiveScope("user-1", FAMILY_ID)
            v.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS,
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"private"}]""")
            v.write("user-1", FAMILY_ID, VaultDatasets.JOURNAL_ENTRIES,
                """[{"id":"j1","member_id":"mem-1","entry_date":"2026-09-05","text":"A quiet walk after breakfast helped.","mood":4,"tags":[],"record_ids":[]}]""")
            v.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "[]")
            v.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, "[]")
        }
    }

    /**
     * The same vault with the journal snapshot MISSING — a device that has never completed a
     * whole-vault sweep, or whose journal file failed to decrypt. The day's read then FAILS rather
     * than answering an empty day, which is the one base a blind whole-day PUT may not be built on.
     * It has its own directory, so it cannot inherit the other's journal.
     */
    private val vaultWithoutJournal by lazy {
        OfflineVault(tmp.newFolder("vault-without-journal")) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { v ->
            v.setActiveScope("user-1", FAMILY_ID)
            v.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS,
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"private"}]""")
            v.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "[]")
            v.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, "[]")
        }
    }

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        // "mem-1" is the signed-in person's own PRIVATE diary, whose prose is sealed on this device
        // before it is queued or sent; an unlocked session holds the key that does it.
        com.dossiermd.security.VaultCustody.storeJournalKey(session.me.id, ByteArray(32) { 9 })
    }

    @After fun teardown() {
        OfflineState.markOnline(); api.stop(); ActivePerson.memberId = null
        com.dossiermd.security.VaultCustody.lockInMemory()
    }

    private fun render(repo: DossierMDRepository) {
        compose.renderScreen {
            JournalScreen(repo, session, preselectMemberId = "mem-1", todayDate = today)
        }
    }

    private fun typeToday(text: String) {
        compose.onNodeWithText("How was your day?").performScrollTo().performTextReplacement(text)
    }

    private fun queue(repo: DossierMDRepository) = runBlocking { repo.offlineQueue()!!.snapshot() }

    @Test fun anOfflineSaveIsCapturedAsAPutAndConfirmedInTheEditor() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vault)
        render(repo)
        compose.awaitText("How was your day?")
        typeToday("Slept badly, headache all afternoon.")
        // Offline the vault answers the day's read, so the save is reachable at all.
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Save today's entry") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Save today's entry").performScrollTo().performClick()
        compose.awaitText(OFFLINE_RECEIPT)

        val queued = queue(repo).single()
        assertEquals("journal_entry", queued.kind)
        assertEquals("journal-entries", queued.pathSuffix)
        // The server call is a whole-day replace, so the replay must be a PUT too.
        assertEquals("PUT", queued.method)
        assertTrue(queued.idempotencyKey, queued.idempotencyKey.matches(Regex("[0-9a-f]{8}-[0-9a-f-]{27}")))
        assertTrue("a known-offline save reached the network: ${api.requests}", api.requests.isEmpty())

        // The day is now visible in place, said in words rather than by tint alone.
        compose.onNodeWithText("Queued", substring = false).performScrollTo().assertIsDisplayed()
        compose.capture("journal-day-queued-offline")

        // And it is the day's entry in the history list too, not only in the editor.
        compose.onNodeWithText("History & mood insights", substring = true).performScrollTo().performClick()
        compose.awaitText("Slept badly, headache all afternoon.")
        assertEquals(2, compose.onAllNodesWithText("Queued", substring = false).fetchSemanticsNodes().size)
    }

    @Test fun aDayCapturedEarlierIsTheDaysEntryWhenTheScreenOpensOffline() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vault)
        runBlocking {
            repo.saveJournalEntry(
                FAMILY_ID,
                JournalEntryUpsert(member_id = "mem-1", entry_date = today.toString(), text = "Slept badly, headache all afternoon.", mood = 2),
            )
        }
        render(repo)
        compose.awaitText(OFFLINE_RECEIPT)
        // Reopened offline, the editor is seeded from the queued body, not from the stale vault.
        compose.onNode(hasText("How was your day?") and hasSetTextAction())
            .assert(hasText("Slept badly, headache all afternoon.", substring = true))
        compose.onNodeWithText("Queued", substring = false).performScrollTo().assertIsDisplayed()
        assertTrue(api.requests.isEmpty())
    }

    @Test fun aDayThatCannotBeReadWithholdsSaveAndSaysWhy() {
        // A whole-day PUT built on a read that FAILED is a blind replace of whatever the
        // server holds. The editor is blank here because we don't know the day, not because the
        // day is empty — so Save is withheld and the reason is said where the button is.
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vaultWithoutJournal)
        render(repo)
        compose.awaitText("How was your day?")
        typeToday("A day this device has never read.")
        compose.awaitText(JOURNAL_UNREADABLE_DAY)
        compose.onNodeWithText("Save today's entry").performScrollTo().assertIsNotEnabled()
        assertTrue("an unread day must capture nothing: ${queue(repo)}", queue(repo).isEmpty())
        assertTrue(api.requests.isEmpty())
    }

    @Test fun aDayThisDeviceAlreadyQueuedStaysEditableEvenWhenItCannotBeRead() {
        // The counterpart to the test above, and the reason the gate is not simply "isSuccess".
        // The editor is seeded from this device's own queued body, and that capture is ALREADY
        // going to replace the server's copy of the day — so refusing the amendment protects
        // nothing and only strands the person in front of their own words.
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vaultWithoutJournal)
        runBlocking {
            repo.saveJournalEntry(
                FAMILY_ID,
                JournalEntryUpsert(member_id = "mem-1", entry_date = today.toString(), text = "First capture.", mood = 2),
            )
        }
        render(repo)
        compose.awaitText(OFFLINE_RECEIPT)
        compose.onNode(hasText("How was your day?") and hasSetTextAction())
            .assert(hasText("First capture.", substring = true))
        // The "can't be opened" copy would be wrong here: the day IS the queued capture.
        compose.onNodeWithText(JOURNAL_UNREADABLE_DAY).assertDoesNotExist()

        typeToday("Amended before it replays.")
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Save today's entry") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Save today's entry").performScrollTo().performClick()
        compose.awaitText(OFFLINE_RECEIPT)

        val queued = queue(repo)
        assertEquals("the amendment is a second capture; the later body replays last", 2, queued.size)
        assertTrue(queued.all { it.kind == "journal_entry" && it.method == "PUT" })
        assertTrue(api.requests.isEmpty())
        // The reopened editor must show the body the QUEUE will replay last, not the earlier one.
        compose.onNode(hasText("How was your day?") and hasSetTextAction())
            .assert(hasText("Amended before it replays.", substring = true))
    }

    @Test fun aRefusedCaptureDoesNotUnlockSaveOnADayThatCannotBeRead() {
        // The escape exists because a queued PUT has ALREADY condemned the server's copy of the
        // day. A capture the server REFUSED (4xx) is retained as "Needs review" and skipped for
        // ever by OfflineQueue.peek, so it condemns nothing — treating it as a base would rebuild
        // Exactly the blind replace: a fresh whole-day replace over a day this device has never read.
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vaultWithoutJournal)
        runBlocking {
            repo.saveJournalEntry(
                FAMILY_ID,
                JournalEntryUpsert(member_id = "mem-1", entry_date = today.toString(), text = "A body the server refused.", mood = 2),
            )
            val q = repo.offlineQueue()!!
            q.setFailure(q.snapshot().single().idempotencyKey, 422)
        }
        render(repo)
        compose.awaitText(REFUSED_ENTRY_RECEIPT)
        // The refused body is still the person's words and is still shown — it is retained, not lost…
        compose.onNode(hasText("How was your day?") and hasSetTextAction())
            .assert(hasText("A body the server refused.", substring = true))
        // …but Save is withheld, and the reason is said where the button is rather than nowhere.
        compose.awaitText(JOURNAL_UNREADABLE_DAY)
        compose.onNodeWithText("Save today's entry").performScrollTo().assertIsNotEnabled()
        assertEquals("nothing new may be captured from an unread day", 1, queue(repo).size)
    }

    @Test fun aRefusedSaveKeepsTheDraftAndADurableActionableReceipt() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"private"}]""")
        api.on("$base/journal-entries", "[]")
        api.on("$base/sleep-entries", "[]")
        api.on("$base/records", "[]")
        api.onMethod("$base/journal-entries", "PUT", """{"detail":"too long"}""", 422)
        val repo = api.signedInRepository(vault)
        render(repo)
        compose.awaitText("How was your day?")
        typeToday("Draft that the server rejects.")
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Save today's entry") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Save today's entry").performScrollTo().performClick()
        compose.awaitText("too long")

        // Refusal follows durable capture: preserve the words, stop replay and offer a way out.
        val refused = queue(repo).single()
        assertEquals(422, refused.failureStatus)
        assertTrue(!refused.willReplay)
        // The receipt's actions compose after the refusal text; wait for them rather than asserting at once.
        compose.awaitText("Retry sync")
        compose.awaitText("Discard")
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Discard", substring = false).assertExists()
        compose.onNode(hasText("How was your day?") and hasSetTextAction())
            .assert(hasText("Draft that the server rejects.", substring = true))
        compose.onNodeWithText("Save today's entry").assertIsDisplayed()
    }
    @Test fun anAcknowledgedEditDoesNotRevertToTheStaleVersionOfTheSameRow() {
        OfflineState.markOnline()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"private"}]""")
        val old = """[{"id":"j1","member_id":"mem-1","entry_date":"2026-09-07","text":"Old words","mood":2,"tags":[],"record_ids":[]}]"""
        api.on("$base/journal-entries", old)
        api.on("$base/sleep-entries", "[]")
        api.on("$base/records", "[]")
        val repo = api.repository(vault)
        render(repo)
        compose.awaitText("How was your day?")
        compose.waitUntil(10_000) { compose.onAllNodes(hasText("Old words", substring = true)).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasText("How was your day?") and hasSetTextAction()).assert(hasText("Old words"))
        runBlocking {
            repo.offlineQueue()!!.enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite("journal-key", "journal_entry", FAMILY_ID,
                "journal-entries", """{"member_id":"mem-1","entry_date":"2026-09-07","text":"New words","mood":3,"tags":[],"record_ids":[]}""", 0, method = "PUT"))
        }
        compose.waitUntil(10_000) { compose.onAllNodes(hasText("New words", substring = true)).fetchSemanticsNodes().isNotEmpty() }
        runBlocking { repo.offlineQueue()!!.acknowledge("journal-key", "j1") }
        compose.waitForIdle()
        compose.onNode(hasText("How was your day?") and hasSetTextAction()).assert(hasText("New words"))
    }

}
