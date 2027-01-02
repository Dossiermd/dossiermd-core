package com.dossiermd.ui

import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.JournalWordsItem
import com.dossiermd.data.JournalWordsUpdate
import com.dossiermd.security.VaultCustody
import com.google.gson.Gson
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
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate
import java.util.concurrent.CopyOnWriteArrayList

/** The author's words leave readable only after their own yes on this phone, and are sealed again when
 *  the journal is private. TWIN: web JournalVisibilityCard.test.tsx, iOS JournalShareTests. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class JournalShareTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val context: android.content.Context get() = ApplicationProvider.getApplicationContext()
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)
    private val sent = CopyOnWriteArrayList<JournalWordsItem>()
    @Volatile private var visibility = "private"
    @Volatile private var rows = emptyList<JournalEntryOut>()

    @Before fun setup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        VaultCustody.storeJournalKey("user-1", ByteArray(32) { 9 })
        api = FakeApi()
        api.on("$base/sleep-entries", "[]").on("$base/records", "[]")
        api.onMethodResponse("$base/members", "GET") {
            json("""[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"$visibility"}]""")
        }
        api.onMethodResponse("$base/journal-entries", "GET") { json(Gson().toJson(rows)) }
        api.onMethodResponse("$base/members/mem-1/journal-visibility", "PATCH") { request ->
            visibility = if (request.body.readUtf8().contains("family")) "family" else "private"
            json("""{"member_id":"mem-1","journal_visibility":"$visibility"}""")
        }
        wordsAnswer { json("""{"skipped_ids":[]}""") }
    }

    @After fun teardown() {
        api.stop(); ActivePerson.memberId = null; VaultCustody.clearAll(); JournalShareAgreement.clear(context)
    }

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("content-type", "application/json").setBody(body)
    private fun wordsAnswer(answer: () -> MockResponse) =
        api.onMethodResponse("$base/members/mem-1/journal-words", "POST") { request ->
            val items = Gson().fromJson(request.body.readUtf8(), JournalWordsUpdate::class.java).entries
            sent += items
            // The server holds them in the form that was sent.
            rows = rows.map { row ->
                val item = items.firstOrNull { it.id == row.id } ?: return@map row
                row.copy(text = item.text.orEmpty(), encrypted_text = item.encrypted_text, author_user_id = if (item.text == null) "user-1" else null)
            }
            answer()
        }
    private fun sealed(day: Int, author: String = "user-1", family: String = FAMILY_ID, member: String = "mem-1") = LocalDate.of(2026, 9, day).toString().let { date ->
        JournalEntryOut("e$day", "mem-1", date, "", encrypted_text = VaultCustody.encryptJournalText("user-1", date, "words $day", family, member),
            author_user_id = author, updated_at = "r$day")
    }
    private fun plain(day: Int) = JournalEntryOut("e$day", "mem-1", LocalDate.of(2026, 9, day).toString(), "words $day", updated_at = "r$day")
    private fun render() = compose.renderScreen { JournalScreen(api.repository(), testSession(), preselectMemberId = "mem-1", todayDate = today) }
    private fun until(condition: () -> Boolean) = compose.waitUntil(10_000) { compose.waitForIdle(); condition() }
    private fun tap(label: String) {
        compose.waitUntil(10_000) { compose.onAllNodes(hasText(label) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(label).performScrollTo().performClick()
    }
    private fun tapInSheet(label: String) {
        tap("Who can see this")
        compose.awaitText(label)
        compose.onNodeWithText(label).performClick()
    }
    private fun agreed() = JournalShareAgreement.given(context, "user-1", FAMILY_ID, "mem-1")

    @Test fun sharingAsksFirstThenSendsTheWordsOldestFirst() {
        rows = listOf(sealed(6), sealed(5))
        render()
        tapInSheet("Share with my family")
        compose.awaitText(JournalShareCopy.body("Ellison household"))
        assertFalse(api.requests.any { it.startsWith("PATCH") || it.startsWith("POST") })
        compose.onNodeWithText(JournalShareCopy.CONFIRM).performClick()
        compose.awaitText("Shared with your family. Never in reports or shares.")
        until { sent.size == 2 }
        assertEquals(listOf(JournalWordsItem("e5", "r5", text = "words 5"), JournalWordsItem("e6", "r6", text = "words 6")), sent.toList())
        assertTrue(agreed())
        assertEquals(0, compose.countOf(JournalShareCopy.NOT_SHARED))
    }

    @Test fun wordsSealedForAnotherJournalAreNeverSharedAndTheCardSaysSo() {
        visibility = "family"
        JournalShareAgreement.set(context, "user-1", FAMILY_ID, "mem-1", true)
        rows = listOf(sealed(6, family = "another-family"), sealed(5, member = "mem-2"), sealed(4))
        render()
        compose.awaitText(JournalElsewhereCopy.notShared(2, fmtDate("2026-09-06")))
        until { sent.isNotEmpty() }
        compose.waitForIdle()
        assertEquals(listOf("e4"), sent.map { it.id })
    }

    /** The screen lists 90 days; what sharing left out before them counts too. */
    @Test fun whatSharingLeftOutCountsInTheWholeJournal() = runBlocking {
        val old = sealed(1, family = "another-family").copy(id = "old", entry_date = "2025-01-01",
            encrypted_text = VaultCustody.encryptJournalText("user-1", "2025-01-01", "old words", "another-family", "mem-1"))
        val left = changeJournalWords(FAMILY_ID, "mem-1", "user-1", "family",
            readPage = { before, _ -> if (before == null) listOf(sealed(6), sealed(5, member = "mem-2"), old) else emptyList() },
            save = {}, agreed = { true }, onProgress = { _, _ -> })
        assertEquals(listOf("e5", "old"), left.map { it.id })
    }

    @Test fun aServerThatSaysSharedNeverGetsTheWordsWithoutAYesOnThisPhone() {
        visibility = "family"
        rows = listOf(sealed(6))
        render()
        compose.awaitText(JournalShareCopy.NOT_SHARED)
        compose.waitForIdle()
        assertTrue(sent.isEmpty())
        tap(JournalShareCopy.SHARE_HERE)
        compose.awaitText(JournalShareCopy.title("Ellison household"))
        assertTrue(sent.isEmpty())
        compose.onNodeWithText(JournalShareCopy.CONFIRM).performClick()
        until { sent.size == 1 }
    }

    @Test fun makingItPrivateClosesItFirstThenSealsTheWords() {
        visibility = "family"
        JournalShareAgreement.set(context, "user-1", FAMILY_ID, "mem-1", true)
        rows = listOf(plain(6))
        render()
        tapInSheet("Make it private again")
        until { sent.size == 1 }
        val writes = api.requests.filter { it.startsWith("PATCH") || it.startsWith("POST") }
        assertTrue(writes.first().contains("journal-visibility"))
        assertNull(sent.single().text)
        assertEquals("words 6", VaultCustody.openJournalText("user-1", "2026-09-06", sent.single().encrypted_text!!)?.takeIf { it.writtenIn(FAMILY_ID, "mem-1") }?.text)
        assertFalse(agreed())
    }

    @Test fun readableWordsOfAPrivateJournalAreSealedWhenItOpensAndTriedOnce() {
        rows = listOf(plain(6))
        wordsAnswer { rows = listOf(plain(6)); json("""{"detail":"later"}""", 429) }
        render()
        compose.awaitText(JournalShareCopy.LOCK_HERE)
        compose.waitForIdle()
        assertEquals(1, sent.size)
        assertNull(sent.single().text)
    }

    @Test fun withoutTheKeyTheCardSaysTheWordsDidNotChange() {
        visibility = "family"
        rows = listOf(plain(6))
        VaultCustody.clearAll()
        render()
        tapInSheet("Make it private again")
        compose.awaitText(JournalShareCopy.NO_KEY)
        assertEquals("private", visibility)
        assertTrue(sent.isEmpty())
    }

    @Test fun aJournalMadePrivateMeanwhileEndsTheAgreement() {
        visibility = "family"
        JournalShareAgreement.set(context, "user-1", FAMILY_ID, "mem-1", true)
        rows = listOf(sealed(6))
        wordsAnswer { json("""{"detail":{"code":"journal_visibility_changed","message":"x"}}""", 409) }
        render()
        until { sent.size == 1 && !agreed() }
    }

    @Test fun everyPageIsReadAndSentInSmallBatches() = runBlocking {
        val all = (0 until 230).map { i ->
            val date = LocalDate.of(2026, 9, 7).minusDays(i.toLong()).toString()
            JournalEntryOut("e$i", "mem-1", date, "words $i", updated_at = "r$i")
        }
        val batches = mutableListOf<List<JournalWordsItem>>()
        changeJournalWords(FAMILY_ID, "mem-1", "user-1", "private",
            readPage = { before, limit -> all.filter { before == null || it.entry_date < before }.take(limit) },
            save = { batches += it }, agreed = { false }, onProgress = { _, _ -> })
        assertEquals(230, batches.sumOf { it.size })
        assertTrue(batches.all { it.size <= 25 })
        assertEquals("e229", batches.first().first().id)
        assertEquals("e0", batches.last().last().id)
    }

    @Test fun anotherAuthorsWordsStayAndTheFamilyIsToldWhy() {
        visibility = "family"
        val theirs = sealed(6, author = "user-2")
        assertTrue(journalWordsToChange(listOf(theirs.copy(text = "x")), "user-1", "family").isEmpty())
        assertEquals(WORDS_NOT_SHARED_NOTE, unreadableNote(theirs, "user-1"))
        assertEquals(SEALED_PROSE_NOTE, unreadableNote(sealed(6), "user-1"))
    }

    /** Byte-identical with web journal.ts and iOS JournalShareCopy. */
    @Test fun theCopyIsTheWebs() {
        val web = java.io.File("../../web/src/lib/journal.ts").readText().replace("\" +\n    \"", "").replace("` +\n    \"", "")
        val unit = "\${unit}"
        listOf(
            JournalShareCopy.title(unit), JournalShareCopy.body(unit), JournalShareCopy.CONFIRM, JournalShareCopy.NOT_SHARED,
            JournalShareCopy.SHARE_HERE, JournalShareCopy.NOT_LOCKED, JournalShareCopy.LOCK_HERE, JournalShareCopy.FAILED, JournalShareCopy.NO_KEY, WORDS_NOT_SHARED_NOTE,
            JournalElsewhereCopy.notShared(1, "\${latest}"), JournalElsewhereCopy.notShared(7, "\${latest}").replace("7", "\${count}"), JournalElsewhereCopy.DICTATED,
        ).forEach { assertTrue(it, web.contains(it)) }
    }
}
