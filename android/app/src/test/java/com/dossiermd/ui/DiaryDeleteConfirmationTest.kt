package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class DiaryDeleteConfirmationTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val day = LocalDate.of(2026, 9, 8)
    // Sealed, as the app saves the author's own words; built once the test holds the key.
    private val journal by lazy { listOf(
        sealedEntry("selected", "2026-09-07", "Selected synthetic entry", 4),
        sealedEntry("survivor", "2026-09-06", "Other synthetic entry", 3),
    ) }
    private fun sealedEntry(id: String, date: String, text: String, mood: Int) = JournalEntryOut(id, "mem-1", date, "", mood,
        encrypted_text = VaultCustody.encryptJournalText("user-1", date, text, FAMILY_ID, "mem-1"), author_user_id = "user-1")
    private val episodes = listOf(
        EpisodeOut("selected", "mem-1", "2026-09-07T08:00:00Z", "2026-09-07T09:00:00Z", "migraine", 4, "Selected synthetic episode"),
        EpisodeOut("survivor", "mem-1", "2026-09-06T08:00:00Z", "2026-09-06T09:00:00Z", "headache", 2, "Other synthetic episode"),
    )
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        VaultCustody.storeJournalKey("user-1", ByteArray(32) { 9 })
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","user_id":"user-1","journal_visibility":"private"}]""")
            .on("$base/journal-entries", gson.toJson(journal))
            .on("$base/episodes", gson.toJson(episodes))
            .on("$base/records", "[]").on("$base/measurements", "[]").on("$base/sleep-entries", "[]")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; VaultCustody.clearAll() }
    private fun render(journalScreen: Boolean, large: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            if (journalScreen) JournalScreen(repo, testSession(), todayDate = day)
            else EpisodesScreen(repo, testSession(), todayDate = day)
        }
        if (journalScreen) {
            // The editor replaces a loader above this section, which moves it: tap once it is there.
            awaitSubstring("How was your day?")
            compose.onNodeWithText("History & mood insights", substring = true).performScrollTo().performClick()
            compose.awaitText("Selected synthetic entry")
        } else awaitSubstring("Selected synthetic episode")
    }
    private fun awaitSubstring(text: String) {
        compose.waitUntil(20_000) { compose.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().isNotEmpty() }
    }
    private fun open(journalScreen: Boolean, index: Int = 0) {
        if (journalScreen) {
            compose.onAllNodesWithText("Delete", substring = false)[index].performScrollTo().performClick()
        } else {
            // An episode is deleted from its details, never by the tap that opens it.
            compose.onNodeWithText(episodes[index].notes!!, substring = true).performScrollTo().performClick()
            compose.awaitText("Delete episode")
            compose.onNodeWithText("Delete episode").performClick()
            compose.awaitText("This can't be undone")
        }
        compose.onNode(isDialog()).assertExists()
    }
    private fun dialogButton(label: String) = compose.onNode(hasText(label, substring = false) and hasAnyAncestor(isDialog()))
    private fun failureAndRetry(journalScreen: Boolean, large: Boolean) {
        render(journalScreen, large)
        open(journalScreen)
        val endpoint = "$base/${if (journalScreen) "journal-entries" else "episodes"}"
        val delete = "$endpoint/selected"
        api.onMethod(delete, "DELETE", "{}", 503, bodyDelayMs = 1500)
        val reads = api.requests.count { it == "GET $endpoint" }
        // Invoke the same pre-recomposition callback twice: only a synchronous guard can reject it.
        val click = dialogButton("Delete").fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        compose.runOnIdle { click(); click() }
        dialogButton("Delete…").assertIsNotEnabled()
        dialogButton("Cancel").assertIsNotEnabled()
        val shown = if (journalScreen) "Could not delete entry." else "Could not delete episode."
        compose.awaitText(shown)
        compose.onNode(hasText(shown, substring = true) and hasAnyAncestor(isDialog())).assertIsDisplayed()
        Assert.assertEquals(1, api.requests.count { it == "DELETE $delete" })
        Assert.assertEquals(reads, api.requests.count { it == "GET $endpoint" })
        compose.captureDialog(if (journalScreen) "journal-delete-failed" else "episodes-delete-failed-dark-large")
        api.onMethod(delete, "DELETE", "", 204, bodyDelayMs = 0)
        api.on(endpoint, if (journalScreen) gson.toJson(journal.drop(1)) else gson.toJson(episodes.drop(1)))
        dialogButton("Delete").performClick()
        compose.waitUntil(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        awaitSubstring(if (journalScreen) "Other synthetic entry" else "Other synthetic episode")
        compose.waitUntil(20_000) { api.requests.count { it == "GET $endpoint" } > reads }
        Assert.assertEquals(2, api.requests.count { it == "DELETE $delete" })
        Assert.assertTrue(api.requests.none { it == "DELETE $endpoint/survivor" })
    }
    @Test fun journalFailureStaysInConfirmationAndRetryDeletesOnlySelectedEntry() = failureAndRetry(true, false)
    @Test fun episodeFailureStaysInConfirmationAndRetryDeletesOnlySelectedEpisode() = failureAndRetry(false, true)
    @Test fun cancellingJournalFailureClearsErrorForAnotherSelectedEntry() {
        render(true)
        open(true)
        api.onMethod("$base/journal-entries/selected", "DELETE", "{}", 503)
        dialogButton("Delete").performClick()
        compose.awaitText("Could not delete entry.")
        dialogButton("Cancel").performClick()
        open(true, 1)
        compose.onNodeWithText("Delete your journal entry for ${fmtDate("2026-09-06")}?").assertExists()
        compose.onAllNodesWithText("Could not delete entry.", substring = true).assertCountEquals(0)
        dialogButton("Cancel").performClick()
        Assert.assertEquals(listOf("DELETE $base/journal-entries/selected"), api.requests.filter { it.startsWith("DELETE ") })
    }
}
