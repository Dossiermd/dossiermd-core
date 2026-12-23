package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.CycleLogOut
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The list read holds the newest days only (two years, 2,000 rows). A day from before it is read
 *  by itself when it is opened. TWIN: web CyclePage.test.tsx, iOS CycleDayEditorSeedTests. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CycleOlderDayTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = "2026-07-15"
    private val old = CycleLogOut("c-old", "mem-1", day, "light", emptyList(), null, "years ago", null, null, null, null, true, "r1")

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/usage", """{"default_private":false}""")
        api.on("$base/pregnancies", "[]")
        api.on("$base/cycle-preference", """{"member_id":"mem-1"}""")
        api.onMethod("$base/cycle-logs", "POST", """{"id":"c-old","member_id":"mem-1","logged_on":"$day","exclude_from_processing":true,"updated_at":"r2"}""")
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline(); ActivePerson.memberId = null }

    /** The list reaches back to 2026-08-20; [day] is answered only by a read of that one day. */
    private fun openOldDay(readList: () -> Unit = {}, readDay: () -> List<CycleLogOut>) {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun cycleLogs(familyId: String, memberId: String?, since: String?, limit: Int?, intimacyOnly: Boolean?, until: String?): List<CycleLogOut> =
                if (since == day && until == day) readDay()
                else {
                    readList()
                    listOf(old.copy(id = "c-new", logged_on = "2026-08-20", flow = null, notes = "recent", exclude_from_processing = false))
                }
        })
        val vm = testViewModel(repo)
        compose.renderScreen { CycleScreen(vm, testSession(), currentDay = "2026-08-30") }
        compose.awaitText("Cycle tools")
        compose.onNodeWithContentDescription("Previous month").performScrollTo().performClick()
        compose.onNode(hasContentDescription(fmtDate(day), substring = true) and hasClickAction()).performScrollTo().performClick()
    }
    private fun awaitEnabled(text: String) = compose.waitUntil(5000) {
        compose.onAllNodes(hasText(text) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
    }
    private fun posted() = run {
        compose.waitUntil(5000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/cycle-logs" } }
        JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
    }

    @Test fun it_shows_its_fields_saves_under_its_revision_and_stays_private() {
        openOldDay { listOf(old) }
        awaitEnabled("Update day")
        compose.onNodeWithText("years ago").assertExists()
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        val body = posted()
        Assert.assertEquals(day, body["logged_on"].asString)
        Assert.assertEquals("light", body["flow"].asString)
        Assert.assertEquals("years ago", body["notes"].asString)
        Assert.assertEquals("r1", body["expected_updated_at"].asString)
        Assert.assertTrue(body["exclude_from_processing"].asBoolean)
    }

    @Test fun a_failed_read_holds_save_until_a_retry_lands() {
        var reads = 0
        openOldDay { if (reads++ == 0) throw IllegalStateException("unreadable") else listOf(old) }
        compose.awaitText("Couldn't load this day, so it can't be saved yet.")
        compose.onNodeWithText("Save day").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Load this day again").performScrollTo().performClick()
        awaitEnabled("Update day")
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        Assert.assertEquals("r1", posted()["expected_updated_at"].asString)
    }

    /** The list failing too says nothing about the day: it stays held, never a blank day to fill in. */
    @Test fun a_failed_list_read_does_not_unlock_an_unread_day() {
        var lists = 0
        openOldDay({ if (lists++ > 0) throw IllegalStateException("unreadable") }) { throw IllegalStateException("unreadable") }
        compose.awaitText("Couldn't load this day, so it can't be saved yet.")
        compose.runOnIdle { OfflineState.markOffline(1L); OfflineState.markOnline() }
        compose.waitForIdle()
        compose.waitUntil(5000) { lists > 1 }
        compose.waitForIdle()
        compose.awaitText("Couldn't load this day, so it can't be saved yet.")
        compose.onNodeWithText("Save day").performScrollTo().assertIsNotEnabled()
    }

    /** A later read that finds nothing (an offline copy that doesn't reach the day) never makes a
     *  private day ordinary under what was typed. */
    @Test fun typed_input_keeps_the_private_day_it_was_typed_over() {
        var gone = false
        openOldDay { if (gone) emptyList() else listOf(old) }
        awaitEnabled("Update day")
        compose.onNodeWithText("years ago").performScrollTo().performTextReplacement("corrected")
        gone = true
        compose.runOnIdle { OfflineState.markOffline(1L); OfflineState.markOnline() }
        compose.waitForIdle()
        compose.waitUntil(5000) { compose.onAllNodesWithText("Clear this day").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        val body = posted()
        Assert.assertEquals("corrected", body["notes"].asString)
        Assert.assertEquals("r1", body["expected_updated_at"].asString)
        Assert.assertTrue(body["exclude_from_processing"].asBoolean)
    }

    /** A sent day from before the list never shows up in it, so it must not read as waiting. */
    @Test fun a_sent_day_from_before_the_list_is_not_waiting() {
        fun captured(key: String, on: String, confirmed: String?) = com.dossiermd.data.offline.OfflineQueue.PendingWrite(
            key, "cycle_log", "f1", "cycle-logs", """{"member_id":"mem-1","logged_on":"$on"}""", 1L, confirmedId = confirmed)
        val listed = listOf(old.copy(id = "c-new", logged_on = "2026-08-20"))
        val pending = listOf(captured("sent-old-day", day, "c-old"), captured("unsent-old-day", day, null),
            captured("sent-listed-day", "2026-08-20", "c-new"), captured("sent-new-day", "2026-08-25", "c-2"))
        Assert.assertEquals(listOf("unsent-old-day", "sent-new-day"),
            unsentCycleDays(pending, listed, "f1", "mem-1", "2026-08-30").map { it.idempotencyKey })
    }

    /** A capture reviewed over a day saved private stays private unless the person chooses otherwise.
     *  Same vectors: iOS CycleDayEditorSeedTests. */
    @Test fun a_reviewed_capture_never_undoes_a_saved_days_privacy() {
        Assert.assertEquals(true, cycleDayPrivacy(null, false, true, false))
        Assert.assertEquals(false, cycleDayPrivacy(false, false, true, false))
        Assert.assertEquals(true, cycleDayPrivacy(null, true, false, false))
        Assert.assertEquals(false, cycleDayPrivacy(null, false, null, true))
        Assert.assertEquals(false, cycleDayPrivacy(null, null, false, true))
        Assert.assertEquals(false, cycleDayPrivacy(null, null, null, false))
        Assert.assertEquals(true, cycleDayPrivacy(null, null, null, null))
    }

    /** Same vectors: web cycle.test.ts, iOS CycleDayEditorSeedTests. */
    @Test fun only_a_day_the_list_cannot_speak_for_is_read_by_itself() {
        val listed = listOf(old.copy(logged_on = "2026-08-30"), old.copy(logged_on = "2026-08-10"))
        val today = "2026-08-30"
        Assert.assertTrue(cycleDayNeedsRead("2023-05-04", listed, today))
        Assert.assertTrue(cycleDayNeedsRead("2026-08-09", listed, today))
        Assert.assertFalse(cycleDayNeedsRead("2026-08-10", listed, today))
        Assert.assertFalse(cycleDayNeedsRead("2026-08-20", listed, today))
        Assert.assertFalse(cycleDayNeedsRead("2026-08-30", emptyList(), today))
        Assert.assertTrue(cycleDayNeedsRead("2026-08-29", emptyList(), today))
    }
}
