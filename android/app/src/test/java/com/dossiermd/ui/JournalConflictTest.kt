package com.dossiermd.ui

import androidx.compose.ui.test.assert
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.JournalEntryUpsert
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.isNewerRevision
import com.dossiermd.data.offline.journalCaptureMatchesRead
import com.dossiermd.security.VaultCustody
import com.google.gson.Gson
import com.google.gson.JsonParser
import java.time.LocalDate
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Words typed into the journal outlive a late read, a save refused because the day changed, and a
 *  closed app. TWIN: web JournalPage.test.tsx ↔ iOS JournalConflictTests.swift. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class JournalConflictTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)
    private val session = testSession()
    private val puts = java.util.concurrent.CopyOnWriteArrayList<JournalEntryUpsert>()
    @Volatile private var stored = "[]"
    private val vault by lazy {
        OfflineVault(tmp.newFolder("vault")) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { it.setActiveScope("user-1", FAMILY_ID) }
    }

    @Before fun setup() {
        ActivePerson.memberId = null
        storeJournalKey()
        OfflineState.markOnline()
        api = FakeApi()
        members("family")
        api.on("$base/sleep-entries", "[]").on("$base/records", "[]")
        api.onMethodResponse("$base/journal-entries", "GET") { json(stored) }
        savesAre { json("""{"id":"j1"}""") }
    }

    @After fun teardown() {
        OfflineState.markOnline(); api.stop(); ActivePerson.memberId = null; VaultCustody.lockInMemory()
    }

    private fun storeJournalKey() = VaultCustody.storeJournalKey("user-1", ByteArray(32) { 9 })

    /** A sign-in clears the keys an earlier one stored, so this one's come after it. */
    private fun signedIn() = api.signedInRepository(vault).also { storeJournalKey() }

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("content-type", "application/json").setBody(body)

    private fun members(visibility: String) = api.on("$base/members",
        """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"$visibility"}]""")

    private fun savesAre(answer: () -> MockResponse) = api.onMethodResponse("$base/journal-entries", "PUT") { request ->
        val body = Gson().fromJson(request.body.readUtf8(), JournalEntryUpsert::class.java)
        // The editor seals the words; read them as the author would.
        puts += body.encrypted_text?.let {
            assertEquals("", body.text)
            body.copy(text = VaultCustody.decryptJournalText("user-1", body.entry_date, it)!!)
        } ?: body
        answer()
    }

    private fun entry(text: String, revision: String, date: String = today.toString()) =
        """[{"id":"j1","member_id":"mem-1","entry_date":"$date","text":"$text","mood":null,"tags":[],"record_ids":[],"updated_at":"$revision"}]"""

    private val refusal =
        """{"detail":{"code":"journal_entry_conflict","message":"${JournalConflictCopy.REFUSED}"}}"""

    private fun render(repo: DossierMDRepository) =
        compose.renderScreen { JournalScreen(repo, session, preselectMemberId = "mem-1", todayDate = today) }

    private val field = (hasContentDescription("How was ", substring = true) or hasContentDescription("Entry for ", substring = true)) and hasSetTextAction()
    private fun type(text: String) { compose.onNode(field).performScrollTo().performTextReplacement(text) }
    private fun holds(text: String) = compose.waitUntil(10_000) {
        compose.onAllNodes(field and hasText(text)).fetchSemanticsNodes().size == 1
    }
    /** A wait on something off screen: reading the tree each time lets the screen's own work run. */
    private fun until(condition: () -> Boolean) = compose.waitUntil(10_000) { compose.waitForIdle(); condition() }
    private fun tap(label: String) {
        compose.waitUntil(10_000) { compose.onAllNodes(hasText(label) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(label).performScrollTo().performClick()
    }

    @Test fun aLateReadNeverReplacesTypedWords() {
        val release = CountDownLatch(1)
        api.onMethodResponse("$base/journal-entries", "GET") { release.await(20, TimeUnit.SECONDS); json(entry("Written on the laptop.", "r1")) }
        render(signedIn())
        compose.awaitText("How was your day?")
        type("Typed before it loaded.")
        release.countDown()
        compose.awaitText(JournalConflictCopy.CHANGED)
        holds("Typed before it loaded.")
        // In the notice and in the list.
        assertEquals(2, compose.countOf("Written on the laptop."))
        assertTrue("Save waits for the choice", compose.onAllNodes(hasText("Save today's entry") and isEnabled()).fetchSemanticsNodes().isEmpty())

        tap(JournalConflictCopy.KEEP_MINE)
        tap("Save today's entry")
        until { puts.isNotEmpty() }
        assertEquals("r1", puts.single().expected_updated_at)
        assertEquals("Typed before it loaded.", puts.single().text)
    }

    @Test fun theSavedEntryCanReplaceTypedWords() {
        val release = CountDownLatch(1)
        api.onMethodResponse("$base/journal-entries", "GET") { release.await(20, TimeUnit.SECONDS); json(entry("Written on the laptop.", "r1")) }
        render(signedIn())
        compose.awaitText("How was your day?")
        type("Typed before it loaded.")
        release.countDown()
        compose.awaitText(JournalConflictCopy.CHANGED)
        tap(JournalConflictCopy.USE_SAVED)
        holds("Written on the laptop.")
        assertTrue(puts.isEmpty())
    }

    /** Sealed again, words from another journal would look written in this one. */
    @Test fun aMoodOnlySaveSendsWordsFromAnotherJournalInTheirOwnSeal() {
        val elsewhere = VaultCustody.encryptJournalText("user-1", today.toString(), "From another family.", "another-family", "mem-1")!!
        stored = entry("", "r1").replace(""""mood":null""", """"mood":null,"author_user_id":"user-1","encrypted_text":"$elsewhere"""")
        savesAre { stored = stored.replace(""""mood":null""", """"mood":4""").replace("r1", "r2"); json("""{"id":"j1"}""") }
        fun reads() = api.requests.count { it.startsWith("GET") && it.contains("/journal-entries") }
        render(signedIn())
        holds("From another family.")
        tap(MOODS.first { it.value == 4 }.let { it.label })
        tap("Save today's entry")
        until { puts.size == 1 }
        assertEquals(4, puts.single().mood)
        assertEquals(elsewhere, puts.single().encrypted_text)
        // Save opens again once the read after it is on the screen. Words typed before that count as a conflict.
        until { reads() > 1 && compose.onAllNodes(hasText("Save today's entry") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        type("From another family, and more.")
        tap("Save today's entry")
        until { puts.size == 2 }
        val here = VaultCustody.openJournalText("user-1", today.toString(), puts.last().encrypted_text!!)!!
        assertEquals("From another family, and more.", here.text)
        assertTrue(here.writtenIn(FAMILY_ID, "mem-1"))
    }

    /** A compromised server can put the caregiver's own sealed words in the journal of a child. */
    @Test fun ownSealedWordsNeverLeaveReadableFromAJournalWithoutALogin() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":false,"user_id":null,"journal_visibility":"private"}]""")
        val mine = VaultCustody.encryptJournalText("user-1", today.toString(), "Mine alone.", FAMILY_ID, "mem-9")!!
        stored = entry("", "r1").replace(""""mood":null""", """"mood":null,"author_user_id":"user-1","encrypted_text":"$mine"""")
        render(signedIn())
        holds("Mine alone.")
        tap(MOODS.first { it.value == 4 }.let { it.label })
        tap("Save today's entry")
        until { puts.size == 1 }
        assertEquals(mine, puts.single().encrypted_text) // savesAre checks that the plain text is empty
        val kept = StoredJournalDraft.of(JournalDraft("Mine alone.", sealed = mine), null, null, today.toString(), FAMILY_ID, "mem-1")!!
        assertEquals("" to mine, kept.text to kept.encrypted_text)
    }

    @Test fun aRefusedSaveIsHeldAndKeepMineReplacesTheVersionShown() {
        stored = entry("Version one.", "r1")
        savesAre { stored = entry("Someone else's words.", "r2"); json(refusal, 409) }
        val repo = signedIn()
        render(repo)
        holds("Version one.")
        type("My words.")
        tap("Save today's entry")
        compose.awaitText(JournalConflictCopy.MINE_HEADING)
        compose.awaitText("My words.")
        // The words wait in one place: the form shows what is saved now.
        holds("Someone else's words.")
        assertEquals("r1", puts.single().expected_updated_at)
        val held = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        assertTrue(isJournalConflict(held) && !held.willReplay)

        savesAre { stored = entry("My words.", "r3"); json("""{"id":"j1"}""") }
        tap(JournalConflictCopy.KEEP_MINE)
        until { puts.size == 2 }
        assertEquals("r2", puts.last().expected_updated_at)
        assertEquals("My words.", puts.last().text)
        holds("My words.")
        until { runBlocking { repo.offlineQueue()!!.snapshot() }.none(::isJournalConflict) }
    }

    @Test fun aReplayedStaleSaveOfAnEarlierDayIsHeldForThePerson() {
        val day = "2026-09-05"
        stored = entry("Written on the laptop.", "r2", day)
        val repo = signedIn()
        runBlocking {
            repo.offlineQueue()!!.apply {
                enqueue(OfflineQueue.PendingWrite("stale-key", "journal_entry", FAMILY_ID, "journal-entries",
                    Gson().toJson(JournalEntryUpsert("mem-1", day, "Typed on the train.", expected_updated_at = "r1")),
                    System.currentTimeMillis(), method = "PUT"))
                setFailure("stale-key", 409, refusal)
            }
        }
        render(repo)
        compose.awaitText("Typed on the train.")
        compose.awaitText(JournalConflictCopy.SAVED_HEADING)
        assertEquals("retrying the same save can never work", 0, compose.countOf("Retry sync"))
        tap(JournalConflictCopy.USE_SAVED)
        until { runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty() }
        assertTrue(puts.isEmpty())
    }

    @Test fun aRefusedSaveOlderThanTheListIsComparedWithItsOwnDay() {
        val day = "2026-03-01"
        api.onMethodResponse("$base/journal-entries", "GET") { request ->
            json(if (request.requestUrl!!.queryParameter("start") == day) entry("Written on the laptop.", "r2", day) else "[]")
        }
        val repo = signedIn()
        runBlocking {
            repo.offlineQueue()!!.apply {
                enqueue(OfflineQueue.PendingWrite("stale-key", "journal_entry", FAMILY_ID, "journal-entries",
                    Gson().toJson(JournalEntryUpsert("mem-1", day, "Typed on the train.", expected_updated_at = "r1")),
                    System.currentTimeMillis(), method = "PUT"))
                setFailure("stale-key", 409, refusal)
            }
        }
        render(repo)
        compose.awaitText("Typed on the train.")
        compose.awaitText("Written on the laptop.")
        tap(JournalConflictCopy.KEEP_MINE)
        until { puts.isNotEmpty() }
        assertEquals("r2", puts.single().expected_updated_at)
        assertEquals("Typed on the train.", puts.single().text)
    }

    private fun unreadable(reason: String, revision: String, date: String = today.toString()) =
        """[{"id":"j1","member_id":"mem-1","entry_date":"$date","text":"","tags":[],"record_ids":[],"updated_at":"$revision","unreadable":"$reason"}]"""

    @Test fun aDeleteNeverRemovesWordsThePersonHasNotSeen() {
        val asked = java.util.concurrent.CopyOnWriteArrayList<String?>()
        val deleteRefusal = """{"detail":{"code":"journal_entry_conflict","message":"This entry changed since you opened it. Nothing was deleted."}}"""
        stored = entry("What I saw.", "2026-09-07T08:00:00+00:00")
        api.onMethodResponse("$base/journal-entries/j1", "DELETE") { request ->
            asked += request.requestUrl!!.queryParameter("expected_updated_at")
            if (asked.size == 1) { stored = entry("Written on the laptop.", "r2"); json(deleteRefusal, 409) }
            else { stored = "[]"; MockResponse().setResponseCode(204) }
        }
        render(signedIn())
        holds("What I saw.")
        compose.onNodeWithContentDescription("Delete entry for ", substring = true).performScrollTo().performClick()
        val confirm = hasText("Delete") and androidx.compose.ui.test.hasAnyAncestor(androidx.compose.ui.test.isDialog())
        compose.onNode(confirm).performClick()
        compose.awaitText("This entry changed since you opened it. Nothing was deleted.")
        compose.onNode(hasText("Written on the laptop.") and androidx.compose.ui.test.hasAnyAncestor(androidx.compose.ui.test.isDialog())).assertExists()
        compose.onNode(confirm).performClick()
        until { asked.size == 2 }
        assertEquals("the offset's plus sign survives the query", listOf("2026-09-07T08:00:00+00:00", "r2"), asked.toList())
        until { compose.onAllNodes(androidx.compose.ui.test.isDialog()).fetchSemanticsNodes().isEmpty() }
    }

    @Test fun keepingTheNewerEntryAfterARefusedDeleteShowsItInTheList() {
        stored = entry("What I saw.", "r1")
        api.onMethodResponse("$base/journal-entries/j1", "DELETE") {
            stored = entry("Written on the laptop.", "r2")
            json("""{"detail":{"code":"journal_entry_conflict","message":"This entry changed since you opened it. Nothing was deleted."}}""", 409)
        }
        render(signedIn())
        holds("What I saw.")
        compose.onNodeWithContentDescription("Delete entry for ", substring = true).performScrollTo().performClick()
        compose.onNode(hasText("Delete") and androidx.compose.ui.test.hasAnyAncestor(androidx.compose.ui.test.isDialog())).performClick()
        compose.awaitText("This entry changed since you opened it. Nothing was deleted.")
        compose.onNodeWithText("Cancel").performClick()
        holds("Written on the laptop.")
    }

    @Test fun aDamagedDayIsReplacedOnlyAfterItsOwnQuestion() {
        stored = unreadable("damaged", "r1")
        render(signedIn())
        compose.awaitText(JournalUnreadableCopy.DAMAGED)
        type("Written again.")
        tap("Save today's entry")
        compose.awaitText(JournalUnreadableCopy.REPLACE_BODY)
        assertTrue(puts.isEmpty())
        compose.onNodeWithText(JournalUnreadableCopy.REPLACE_CONFIRM).performClick()
        until { puts.isNotEmpty() }
        assertEquals("r1", puts.single().expected_updated_at)
        assertTrue(puts.single().replace_unreadable)
    }

    @Test fun aLockedDayIsNeitherReplacedNorDeleted() {
        stored = unreadable("locked", "r1")
        render(signedIn())
        compose.awaitText(JournalUnreadableCopy.LOCKED)
        type("Mine.")
        compose.waitForIdle()
        assertTrue(compose.onAllNodes(hasText("Save today's entry") and isEnabled()).fetchSemanticsNodes().isEmpty())
        assertEquals(0, compose.onAllNodes(hasContentDescription("Delete entry for ", substring = true)).fetchSemanticsNodes().size)
        holds("Mine.")
    }

    @Test fun aHeldSaveOfADamagedDayAsksBeforeItReplaces() {
        val day = "2026-09-05"
        stored = unreadable("damaged", "r1", day)
        val repo = signedIn()
        runBlocking {
            repo.offlineQueue()!!.apply {
                enqueue(OfflineQueue.PendingWrite("held-key", "journal_entry", FAMILY_ID, "journal-entries",
                    Gson().toJson(JournalEntryUpsert("mem-1", day, "Typed on the train.", expected_updated_at = "r1")),
                    System.currentTimeMillis(), method = "PUT"))
                setFailure("held-key", 409, """{"detail":{"code":"journal_entry_unreadable","message":"${JournalUnreadableCopy.REFUSED}"}}""")
            }
        }
        render(repo)
        compose.awaitText("Typed on the train.")
        compose.awaitText(JournalConflictCopy.DISCARD_MINE)
        tap(JournalConflictCopy.KEEP_MINE)
        compose.awaitText(JournalUnreadableCopy.REPLACE_BODY)
        assertTrue(puts.isEmpty())
        compose.onNodeWithText(JournalUnreadableCopy.REPLACE_CONFIRM).performClick()
        until { puts.isNotEmpty() }
        assertEquals("Typed on the train.", puts.single().text)
        assertTrue(puts.single().replace_unreadable)
    }

    @Test fun aHeldSaveOfALockedDayCanOnlyBeDiscarded() {
        val day = "2026-09-05"
        stored = unreadable("locked", "r1", day)
        val repo = signedIn()
        runBlocking {
            repo.offlineQueue()!!.apply {
                enqueue(OfflineQueue.PendingWrite("held-key", "journal_entry", FAMILY_ID, "journal-entries",
                    Gson().toJson(JournalEntryUpsert("mem-1", day, "Typed on the train.", expected_updated_at = "r1")),
                    System.currentTimeMillis(), method = "PUT"))
                setFailure("held-key", 409, refusal)
            }
        }
        render(repo)
        compose.awaitText(JournalConflictCopy.DISCARD_MINE)
        assertEquals(0, compose.countOf(JournalConflictCopy.KEEP_MINE))
        tap(JournalConflictCopy.DISCARD_MINE)
        until { runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty() }
        assertTrue(puts.isEmpty())
    }

    /** Byte-identical with web journal.ts and iOS JournalConflictTests. */
    @Test fun theUnreadableEntryCopy() {
        assertEquals("The entry saved for this day is damaged and can't be opened.", JournalUnreadableCopy.DAMAGED)
        assertEquals("The entry saved for this day is locked with a key that isn't available here, so it can't be opened or replaced.", JournalUnreadableCopy.LOCKED)
        assertEquals("What it says can't be shown. Replacing it removes it for good.", JournalUnreadableCopy.REPLACE_BODY)
    }

    @Test fun aDayIsSavableAgainAfterItsSavedEntryWasDeleted() {
        // The save lands and the entry is deleted elsewhere before this device reads it back.
        render(signedIn())
        compose.awaitText("How was your day?")
        type("First words.")
        tap("Save today's entry")
        until { puts.size == 1 }
        holds("")
        type("Second words.")
        tap("Save today's entry")
        until { puts.size == 2 }
        assertNull(puts.last().expected_updated_at)
        assertEquals("Second words.", puts.last().text)
    }

    @Test fun aConflictWaitsForALiveReadBeforeOfferingAChoice() {
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS,
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"family"}]""")
        vault.write("user-1", FAMILY_ID, VaultDatasets.JOURNAL_ENTRIES, entry("An old copy.", "r1"))
        vault.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "[]")
        vault.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, """{"rows":[],"complete":true}""")
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vault)
        runBlocking {
            repo.offlineQueue()!!.apply {
                enqueue(OfflineQueue.PendingWrite("stale-key", "journal_entry", FAMILY_ID, "journal-entries",
                    Gson().toJson(JournalEntryUpsert("mem-1", today.toString(), "Typed on the train.", expected_updated_at = "r1")),
                    1_788_851_100_000L, method = "PUT"))
                setFailure("stale-key", 409, refusal)
            }
        }
        render(repo)
        compose.awaitText("Typed on the train.")
        compose.awaitText(JournalConflictCopy.UNREAD)
        assertEquals(0, compose.countOf(JournalConflictCopy.USE_SAVED))
    }

    @Test fun aDictatedNoteIsSealedOntoTheNewerEntryWhenConfirmedAgain() {
        members("private")
        val now = LocalDate.now(displayZone()).toString() // the card dates a note by the real clock
        stored = entry("Version one.", "r1", now)
        val sent = java.util.concurrent.CopyOnWriteArrayList<String>()
        val revisions = java.util.concurrent.CopyOnWriteArrayList<String?>()
        api.onMethod("$base/voice-intent", "POST", Gson().toJson(com.dossiermd.data.VoiceIntentOut(
            "journal", .91, "felt tired", "mem-1", "Robert Ellison", "Note", journal_text = "felt tired")))
        api.onMethodResponse("$base/voice-intent/apply-batch", "POST") { request ->
            sent += request.getHeader("Idempotency-Key").orEmpty()
            revisions += JsonParser.parseString(request.body.readUtf8()).asJsonObject["actions"].asJsonArray.single()
                .asJsonObject["journal_expected_updated_at"]?.asString
            if (sent.size == 1) { stored = entry("Version two.", "r2", now); json(refusal, 409) } else json("""{"results":[]}""")
        }
        compose.renderScreen { VoiceAssistant(signedIn(), session, {}, initialMemberId = "mem-1") }
        compose.awaitText("Type instead"); compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").performScrollTo().performTextReplacement("felt tired")
        compose.onNodeWithText("Parse").performClick()
        compose.awaitText("91% sure")
        compose.onNodeWithTag("voice-confirm-save").performClick()
        compose.awaitText(VOICE_JOURNAL_DAY_CHANGED)
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        compose.onNodeWithTag("voice-confirm-save").performClick()
        until { sent.size == 2 }
        assertEquals(listOf("r1", "r2"), revisions.toList())
        assertEquals("the refused batch spent no receipt", sent[0], sent[1])
    }

    @Test fun anUnsavedPrivateDraftIsKeptSealedAndComesBack() {
        members("private")
        val repo = signedIn()
        val day = "2026-09-05"
        val dataset = VaultDatasets.journalDraft("mem-1", day)
        val kept = StoredJournalDraft.of(JournalDraft("Half a thought", 4, listOf("work")), null, "user-1", day, FAMILY_ID, "mem-1")!!
        assertEquals("", kept.text)
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", day, kept)
        render(repo)
        compose.awaitText(JournalConflictCopy.RESTORED)
        holds("Half a thought")
        compose.awaitText("Entry for ${fmtDate(day)}")

        type("Half a thought more")
        until {
            val raw = vault.read("user-1", FAMILY_ID, dataset)?.first
            raw != null && !raw.contains("Half") &&
                Gson().fromJson(raw, StoredJournalDraft::class.java).open("user-1", day)?.text == "Half a thought more"
        }
        // Another login never sees it, and giving it up removes it and returns to today.
        assertEquals(StoredJournalDrafts(), runBlocking { repo.journalDrafts("user-2", FAMILY_ID, "mem-1") })
        tap(JournalConflictCopy.DISCARD_DRAFT)
        compose.awaitText("How was your day?")
        holds("")
        until { vault.read("user-1", FAMILY_ID, dataset) == null }
    }

    private fun draftFile(day: String) =
        tmp.root.walk().single { it.name == VaultDatasets.journalDraft("mem-1", day) + ".bin" }

    @Test fun wordsThatCanNeverOpenAreKeptUntilDiscarded() {
        val repo = signedIn()
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", today.toString(), StoredJournalDraft("Lost words"))
        assertEquals(1, runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }.kept.size)
        val file = draftFile(today.toString())
        // The list of files counts, not the manifest: a lost stamp must not hide the words.
        java.io.File(file.parentFile, "manifest.json").delete()
        file.writeBytes(file.readBytes().also { it[it.lastIndex] = (it.last() + 1).toByte() })
        val bytes = file.readBytes()
        val date = fmtDate(today.toString())
        render(repo)
        compose.awaitText(UnreadableDraftCopy.line(date, damaged = true) + " " + UnreadableDraftCopy.NOT_KEPT)

        // Neither typing, emptying the editor nor saving the day touches the file.
        type("New words.")
        compose.mainClock.advanceTimeBy(1_000); compose.waitForIdle()
        type("")
        savesAre { stored = entry("New words.", "r1"); json("""{"id":"j1"}""") }
        type("New words.")
        tap("Save today's entry")
        until { puts.isNotEmpty() && runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty() }
        runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") } // after every earlier write
        org.junit.Assert.assertArrayEquals(bytes, file.readBytes())

        tap(UnreadableDraftCopy.DISCARD)
        compose.awaitText(UnreadableDraftCopy.discardBody(date))
        compose.onNodeWithText("Cancel").performClick()
        compose.waitForIdle()
        assertTrue(file.exists())
        tap(UnreadableDraftCopy.DISCARD)
        compose.onNodeWithText("Discard").performClick()
        until { !file.exists() }
        until { compose.onAllNodes(hasText(UnreadableDraftCopy.DISCARD)).fetchSemanticsNodes().isEmpty() }
        // Words typed for the day are kept again.
        type("Later words.")
        until { file.exists() }
    }

    @Test fun wordsThatMayOpenLaterAreKeptAndNotOfferedForDeletion() {
        var answers = true
        val key = SecretKeySpec(ByteArray(32) { 7 }, "AES")
        val fragile = OfflineVault(tmp.newFolder("fragile")) { if (answers) key else throw java.security.ProviderException("busy") }
            .also { it.setActiveScope("user-1", FAMILY_ID) }
        val repo = api.signedInRepository(fragile)
        val older = "2026-09-01"
        // Today's saved entry says the same: that must not make the older day's words look saved.
        stored = entry("Half a thought", "r1")
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", older, StoredJournalDraft("Half a thought"))
        assertEquals(older, runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }.kept.single().first)
        answers = false
        fragile.forgetOpened()
        val owner = object : androidx.lifecycle.LifecycleOwner {
            val registry = androidx.lifecycle.LifecycleRegistry(this)
            override val lifecycle get() = registry
        }
        compose.runOnUiThread { owner.registry.currentState = androidx.lifecycle.Lifecycle.State.RESUMED }
        compose.renderScreen {
            androidx.compose.runtime.CompositionLocalProvider(androidx.lifecycle.compose.LocalLifecycleOwner provides owner) {
                JournalScreen(repo, session, preselectMemberId = "mem-1", todayDate = today)
            }
        }
        compose.awaitText(UnreadableDraftCopy.line(fmtDate(older), damaged = false))
        compose.onNodeWithText(UnreadableDraftCopy.DISCARD).assertDoesNotExist()
        assertFalse(runBlocking { repo.discardJournalDraft("user-1", FAMILY_ID, "mem-1", older) })
        answers = true
        assertEquals("Half a thought", runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }.kept.single().second.text)
        // Words that open are never discarded either.
        assertFalse(runBlocking { repo.discardJournalDraft("user-1", FAMILY_ID, "mem-1", older) })
        // Typing before today's entry lands would ask which of the two to keep.
        holds("Half a thought")
        // Coming back to the app reads them again, but never over typed words: they wait for a free form.
        // Typing before today's entry has landed would ask which words to keep instead.
        holds("Half a thought")
        type("Something else")
        compose.runOnUiThread { owner.registry.currentState = androidx.lifecycle.Lifecycle.State.CREATED }
        compose.runOnUiThread { owner.registry.currentState = androidx.lifecycle.Lifecycle.State.RESUMED }
        compose.waitForIdle()
        holds("Something else")
        compose.onNodeWithText(UnreadableDraftCopy.line(fmtDate(older), damaged = false)).assertExists()
        type("Half a thought")
        compose.awaitText("Entry for ${fmtDate(older)}")
        holds("Half a thought")
        compose.awaitText(JournalConflictCopy.RESTORED)
        compose.onNodeWithText(UnreadableDraftCopy.line(fmtDate(older), damaged = false)).assertDoesNotExist()
        assertEquals("Half a thought", runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }.kept.single().second.text)
    }

    /** The shell's notice discards the key; until then nothing new could be kept in the words' place. */
    @Test fun wordsUnderADeadVaultKeyAreNotOfferedForDeletion() {
        val repo = api.signedInRepository(vault)
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", today.toString(), StoredJournalDraft("Lost words"))
        runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }
        val keyFile = tmp.root.walk().single { it.name == "vault.key" }
        keyFile.writeBytes(ByteArray(3) { 1 })
        assertEquals(listOf(UnreadableJournalDraft(today.toString(), false)), runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }.unreadable)
        keyFile.delete()
        assertEquals(listOf(UnreadableJournalDraft(today.toString(), true)), runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }.unreadable)
    }

    /** Typed words stay on screen, and are kept again once the dead key and the lost words are discarded. */
    @Test fun discardingADeadKeyReachesAnOpenJournal() {
        val repo = signedIn()
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", today.toString(), StoredJournalDraft("Lost words"))
        runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }
        tmp.root.walk().single { it.name == "vault.key" }.writeBytes(ByteArray(3) { 1 })
        render(repo)
        compose.awaitText(UnreadableDraftCopy.line(fmtDate(today.toString()), damaged = false) + " " + UnreadableDraftCopy.NOT_KEPT)
        type("New words")
        runBlocking { assertTrue(repo.offlineQueue()!!.discardUnreadable(com.dossiermd.data.offline.QueueDamage.KEY_ONLY)) }
        compose.awaitText(UnreadableDraftCopy.line(fmtDate(today.toString()), damaged = true) + " " + UnreadableDraftCopy.NOT_KEPT)
        holds("New words")
        tap(UnreadableDraftCopy.DISCARD)
        compose.onNodeWithText("Discard").performClick()
        until { runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }.kept.singleOrNull()?.second?.open("user-1", today.toString())?.text == "New words" }
    }

    /** A save that failed keeps the form: looking again for the lost words must not empty it. */
    @Test fun aFailedSaveKeepsTheDayOnScreenWhenTheKeyIsDiscarded() {
        stored = entry("Saved words", "r1")
        val repo = signedIn()
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", "2026-09-01", StoredJournalDraft("Lost words"))
        runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }
        tmp.root.walk().single { it.name == "vault.key" }.writeBytes(ByteArray(3) { 1 })
        render(repo)
        holds("Saved words")
        tap("Save today's entry")
        compose.awaitText(com.dossiermd.data.offline.VAULT_KEY_DAMAGED_MESSAGE)
        runBlocking { assertTrue(repo.offlineQueue()!!.discardUnreadable(com.dossiermd.data.offline.QueueDamage.KEY_ONLY)) }
        compose.awaitText(UnreadableDraftCopy.line(fmtDate("2026-09-01"), damaged = true))
        holds("Saved words")
    }

    /** A password reset makes a new journal key; words sealed with the old one never open again. */
    @Test fun wordsSealedWithAReplacedJournalKeyCanBeDiscarded() {
        val repo = signedIn()
        val day = today.toString()
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", day, StoredJournalDraft.of(JournalDraft("Sealed"), null, "user-1", day, FAMILY_ID, "mem-1"))
        fun unreadable() = openJournalDrafts(runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }, "user-1").unreadable
        fun discard() = runBlocking { repo.discardJournalDraft("user-1", FAMILY_ID, "mem-1", day) }
        assertEquals(emptyList<UnreadableJournalDraft>(), unreadable())
        VaultCustody.lockInMemory()
        assertEquals("a locked key may come back", listOf(UnreadableJournalDraft(day, false)), unreadable())
        assertFalse(discard())
        VaultCustody.storeJournalKey("user-1", ByteArray(32) { 8 })
        assertEquals(listOf(UnreadableJournalDraft(day, true)), unreadable())
        assertTrue(discard())
        assertTrue("words already gone are discarded", discard())
        assertEquals(emptyList<UnreadableJournalDraft>(), unreadable())
    }

    @Test fun aNewerBuildsWordsAndUnknownShapesAreNotDamage() {
        val repo = api.signedInRepository(vault)
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", "2026-09-05", StoredJournalDraft("Newer"))
        vault.write("user-1", FAMILY_ID, VaultDatasets.journalDraft("mem-1", "2026-09-04"), """{"v":2,"body":"Other"}""")
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", "2026-09-03", StoredJournalDraft("Older"))
        runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }
        draftFile("2026-09-05").let { it.writeBytes(it.readBytes().also { b -> b[0] = 9 }) }
        val found = openJournalDrafts(runBlocking { repo.journalDrafts("user-1", FAMILY_ID, "mem-1") }, "user-1")
        assertEquals(listOf(UnreadableJournalDraft("2026-09-05", false), UnreadableJournalDraft("2026-09-04", false)), found.unreadable)
        assertEquals("an older readable draft still comes back", "Older", found.newest?.words?.text)
    }

    @Test fun aDiscardThatFailsSaysSo() {
        val asked = java.util.concurrent.atomic.AtomicInteger()
        compose.renderScreen {
            UnreadableJournalDraftNotice(UnreadableJournalDraft("2026-09-05", damaged = true), editing = false) { asked.incrementAndGet() > 1 }
        }
        repeat(2) { round ->
            compose.onNodeWithText(UnreadableDraftCopy.DISCARD).performClick()
            compose.onNodeWithText("Discard").performClick()
            until { asked.get() == round + 1 }
            until { compose.onAllNodes(hasText(UnreadableDraftCopy.DISCARD_FAILED)).fetchSemanticsNodes().size == 1 - round }
        }
    }

    /** Byte-identical with iOS JournalConflictTests. */
    @Test fun theUnreadableDraftCopy() {
        assertEquals("Unsaved words for 5 Sep 2026 can't be opened on this device right now. They are kept.", UnreadableDraftCopy.line("5 Sep 2026", false))
        assertEquals("Unsaved words for 5 Sep 2026 can't be opened on this device any more. They are kept until you discard them.", UnreadableDraftCopy.line("5 Sep 2026", true))
        assertEquals("The unsaved words for 5 Sep 2026 can never be opened again. Discarding deletes them from this device, and they can't be recovered. If you saved an entry for that day, it stays as it is.", UnreadableDraftCopy.discardBody("5 Sep 2026"))
        assertEquals("What you type for this day isn't kept on this device until you save it.", UnreadableDraftCopy.NOT_KEPT)
        assertEquals("Discard unreadable words", UnreadableDraftCopy.DISCARD)
        assertEquals("Discard unreadable words?", UnreadableDraftCopy.DISCARD_TITLE)
        assertEquals("Couldn't discard the unreadable words. Try again.", UnreadableDraftCopy.DISCARD_FAILED)
    }

    @Test fun aRestoredDraftOfAnotherVersionAsksWhichToKeep() {
        stored = entry("Written on the laptop.", "r2")
        val repo = signedIn()
        repo.keepJournalDraft("user-1", FAMILY_ID, "mem-1", today.toString(), StoredJournalDraft("Started yesterday", base = "r1"))
        render(repo)
        compose.awaitText(JournalConflictCopy.CHANGED)
        holds("Started yesterday")
    }

    @Test fun aSavedEntryLeavesNoDraft() {
        savesAre { stored = entry("All done.", "r1"); json("""{"id":"j1"}""") }
        val repo = signedIn()
        render(repo)
        compose.awaitText("How was your day?")
        type("All done.")
        val dataset = VaultDatasets.journalDraft("mem-1", today.toString())
        until { vault.read("user-1", FAMILY_ID, dataset) != null }
        tap("Save today's entry")
        until { vault.read("user-1", FAMILY_ID, dataset) == null }
        until { puts.isNotEmpty() } // the draft goes once the save is queued, before it is sent
        assertNull("the first save of a day says that none was saved", puts.single().expected_updated_at)
        // The next save names the version the first one made.
        until { runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty() }
        type("All done, and more.")
        tap("Save today's entry")
        until { puts.size == 2 }
        assertEquals("r1", puts.last().expected_updated_at)
    }

    // TWIN: web journal.test.ts draftWorthRestoring ↔ iOS JournalConflictTests.
    @Test fun onlyWordsThatDifferFromTheSavedEntryAreWorthRestoring() {
        val saved = JournalDraft("Slept well", 4, listOf("work", "social"), listOf("r1", "r2"))
        assertFalse(draftWorthRestoring(null, saved))
        assertFalse(draftWorthRestoring(JournalDraft("   "), null))
        assertTrue(draftWorthRestoring(JournalDraft(mood = 3), null))
        assertTrue(draftWorthRestoring(JournalDraft("Slept well"), null))
        assertFalse(draftWorthRestoring(saved.copy(tags = listOf("social", "work"), conditions = listOf("r2", "r1")), saved))
        assertFalse(draftWorthRestoring(saved.copy(text = "Slept well  "), saved))
        assertTrue(draftWorthRestoring(saved.copy(mood = 2), saved))
        assertTrue(draftWorthRestoring(saved.copy(text = "Slept badly"), saved))
    }

    @Test fun typedWordsNeverBorrowANewerRevision() {
        val editor = JournalEditorState()
        editor.follow(JournalDraft("one"), "r1")
        assertEquals("r1", editor.base)
        editor.text = "one and a half"
        editor.follow(JournalDraft("two"), "r2")
        assertEquals("one and a half", editor.text)
        assertEquals("r1", editor.base)
        assertTrue(editor.moved("r2"))
        // The same content under a new revision is this editor's own save landing.
        editor.follow(JournalDraft("one"), "r3")
        assertEquals("r3", editor.base)
        assertFalse(editor.moved("r3"))
    }

    @Test fun aDamagedDayThatOpensAgainIsStillUnseen() {
        val damaged = JournalEntryOut("j1", "mem-1", today.toString(), "", null, updated_at = "r1", unreadable = "damaged")
        val opened = damaged.copy(text = "Readable after all.", unreadable = null)
        val editor = JournalEditorState()
        editor.follow(JournalDraft(), seenRevision(damaged))
        assertEquals("r1", sentRevision(editor.base))
        editor.text = "Written again."
        editor.follow(JournalDraft("Readable after all."), seenRevision(opened))
        assertTrue(editor.moved(seenRevision(opened)))
        // The other way round the person has seen the words: only the question before a save is new.
        editor.keepMine(JournalDraft("Readable after all."), seenRevision(opened))
        editor.follow(JournalDraft(), seenRevision(damaged))
        assertFalse(editor.moved(seenRevision(damaged)))
    }

    @Test fun wordsAddedToARestoredDraftFollowItsOwnSave() {
        val editor = JournalEditorState()
        editor.restore(JournalDraft("restored"), "r1")
        editor.follow(JournalDraft("before"), "r1")
        assertTrue(editor.restored)
        editor.text = "restored, and more"
        editor.keepMine(JournalDraft("restored"), "r1") // the first words were sent
        editor.follow(JournalDraft("restored"), "r2")
        assertFalse(editor.moved("r2"))
        assertEquals("restored, and more", editor.text)
    }

    @Test fun aConfirmedSaveIsReconciledByAnyNewerRevision() {
        val body = JournalEntryUpsert("mem-1", today.toString(), "Mine", expected_updated_at = "r1")
        val write = OfflineQueue.PendingWrite("k", "journal_entry", FAMILY_ID, "journal-entries", Gson().toJson(body), 1, method = "PUT", confirmedId = "j1")
        fun row(text: String, revision: String?) = JournalEntryOut("j1", "mem-1", today.toString(), text, null, updated_at = revision)
        assertFalse(journalCaptureMatchesRead(write, listOf(row("Before", "r1")), listOf(write)))
        assertFalse(journalCaptureMatchesRead(write, listOf(row("Before", null)), listOf(write)))
        assertTrue(journalCaptureMatchesRead(write, listOf(row("Changed again since", "r3")), listOf(write)))
        // An offline copy from before the version this save replaced.
        assertFalse(journalCaptureMatchesRead(write, listOf(row("Long before", "r0")), listOf(write)))
        assertTrue(isNewerRevision("2026-09-07T10:00:00.5Z", "2026-09-07T10:00:00Z"))
        assertFalse(isNewerRevision("2026-09-07T10:00:00Z", "2026-09-07T10:00:00.5Z"))
    }

    @Test fun aFailedTopUpOfTheOfflineCopyIsTriedAgain() {
        val reads = java.util.concurrent.atomic.AtomicInteger()
        api.onMethodResponse("$base/journal-entries", "GET") {
            if (reads.incrementAndGet() == 1) json("""{"detail":"busy"}""", 503) else json(entry("Saved.", "r1"))
        }
        val repo = signedIn()
        runBlocking { repo.saveJournalEntry(FAMILY_ID, JournalEntryUpsert("mem-1", today.toString(), "Saved.")) }
        until { vault.read("user-1", FAMILY_ID, VaultDatasets.JOURNAL_ENTRIES)?.first?.contains("r1") == true }
        assertEquals(2, reads.get())
        assertEquals("Saved.", JsonParser.parseString(vault.read("user-1", FAMILY_ID, VaultDatasets.JOURNAL_ENTRIES)!!.first)
            .asJsonArray.single().asJsonObject["text"].asString)
    }
}
