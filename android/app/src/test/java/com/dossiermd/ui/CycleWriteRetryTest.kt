package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class CycleWriteRetryTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = org.junit.rules.TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = mutableStateOf("2026-08-30")
    private val entry = """{"id":"c1","member_id":"mem-1","logged_on":"2026-08-30","flow":"light","symptoms":[],"notes":"Retained note","bbt":36.6,"exclude_from_processing":true,"updated_at":"r0"}"""
    private val event = """{"id":"e1","member_id":"mem-1","event_type":"cycle","scheduled_for":"2026-08-30","scheduled_time":"20:00","title":"Log your cycle","status":"scheduled","recurrence_interval":1,"recurrence_unit":"day"}"""
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/usage", """{"default_private":true}""")
        api.on("$base/cycle-logs", "[]")
        api.on("$base/events", "[]")
        api.on("$base/pregnancies", "[]")
        api.on("$base/cycle-preference", """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; DateFormatPrefs.clear() }
    private fun open(scale: Float = 1f, repo: com.dossiermd.data.DossierMDRepository = api.repository(), signedIn: () -> Unit = {}): MainViewModel {
        val session = testSession(format = AccountFormatPreferences(country = "US", timezone = "UTC"))
        val vm = compose.loggedInTestViewModel(repo, session)
        signedIn()
        compose.renderScreen(fontScale = scale, theme = if (scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            CycleScreen(vm, session, currentDay = day.value)
        }
        compose.awaitText("Cycle tools")
        // A read that lands later moves the page under a tap.
        compose.settleFakeApi()
        return vm
    }
    private fun writes(method: String, endpoint: String) = api.requestBodies.filter { it.first == method && it.second == "$base/$endpoint" }
    private fun assertSame(method: String, endpoint: String) {
        val rows = writes(method, endpoint)
        Assert.assertEquals(2, rows.size)
        Assert.assertEquals(rows[0].third, rows[1].third)
    }

    @Test fun recentEntryTagsArePresentationNotDisabledControls() {
        api.on("$base/cycle-logs", "[$entry]")
        open()
        compose.awaitText("Private")
        compose.onNode(hasText("Light", substring = false) and isNotEnabled(), useUnmergedTree = true).assertDoesNotExist()
        compose.onNode(hasText("Private", substring = false) and isNotEnabled(), useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithText("Light", substring = false, useUnmergedTree = true).assertHasNoClickAction()
        compose.onNodeWithText("Private", substring = false, useUnmergedTree = true).assertHasNoClickAction()
    }

    @Test fun failedPrivateDayUpdateRetainsClinicalValuesAndClosesOnlyOnReceipt() {
        api.on("$base/cycle-logs", "[$entry]")
        api.onMethod("$base/cycle-logs", "POST", "{}", 503)
        open()
        compose.awaitText("Private")
        // "Symptoms" is the one chip that preselects nothing (cycleChipPrefill), so the editor
        // opens on the stored day exactly as it did before the chips gained their own fields.
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Changed private note")
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        // The day is a keyed write, so a 503 is unconfirmed (its old "Couldn't save
        // this day." copy is gone); the edited values stay, locked for Retry of the same day.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Changed private note").assertExists()
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN, substring = true).performScrollTo()
        compose.capture("cycle-day-save-failed")
        api.onMethod("$base/cycle-logs", "POST", entry, 200, 1200)
        // The unknown attempt is locked: Retry (not Update day) resends the same frozen day.
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Close day editor").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Close day editor").fetchSemanticsNodes().isEmpty() }
        assertSame("POST", "cycle-logs")
        val json = JsonParser.parseString(writes("POST", "cycle-logs").last().third).asJsonObject
        Assert.assertEquals("2026-08-30", json["logged_on"].asString)
        Assert.assertEquals("mem-1", json["member_id"].asString)
        Assert.assertEquals("Changed private note", json["notes"].asString)
        Assert.assertEquals(36.6, json["bbt"].asDouble, 0.001)
        Assert.assertTrue(json["exclude_from_processing"].asBoolean)
        val keys = api.createKeys("$base/cycle-logs")
        Assert.assertEquals(2, keys.size)
        Assert.assertEquals("Retry resends the same key", keys.first(), keys.last())
    }

    private fun dayDeletes(onFirst: () -> Unit): MutableList<String?> {
        val asked = java.util.concurrent.CopyOnWriteArrayList<String?>()
        api.onMethodResponse("$base/cycle-logs/c1", "DELETE") { request ->
            asked += request.requestUrl!!.queryParameter("expected_updated_at")
            if (asked.size > 1) okhttp3.mockwebserver.MockResponse().setResponseCode(204)
            else {
                onFirst()
                okhttp3.mockwebserver.MockResponse().setResponseCode(409).setHeader("content-type", "application/json")
                    .setBody("""{"detail":{"code":"cycle_day_conflict","message":"$CYCLE_DAY_DELETE_CONFLICT"}}""")
            }
        }
        return asked
    }
    private fun revised(note: String, revision: String) =
        "[${entry.replace("Retained note", note).replace("\"r0\"", "\"$revision\"")}]"

    @Test fun clearingADayThatChangedShowsTheNewerDayFirst() {
        api.on("$base/cycle-logs", revised("Retained note", "r1"))
        val asked = dayDeletes { api.on("$base/cycle-logs", revised("Server note", "r2")) }
        open()
        compose.awaitText("Private")
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Clear this day").performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.awaitText(CYCLE_DAY_DELETE_CONFLICT)
        compose.awaitText("Server note")
        compose.onNodeWithText("Delete day").assertDoesNotExist()
        compose.onNodeWithText("Clear this day").performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); asked.size == 2 }
        Assert.assertEquals(listOf("r1", "r2"), asked.toList())
    }

    private val damagedDay = """{"id":"c1","member_id":"mem-1","logged_on":"2026-08-30","symptoms":[],"exclude_from_processing":false,"updated_at":"r1","unreadable":"damaged"}"""

    @Test fun aDamagedDaySaysSoAndIsReplacedOnlyAfterAQuestion() {
        api.on("$base/cycle-logs", "[$damagedDay]")
        api.onMethod("$base/cycle-logs", "POST", entry, 200)
        open()
        compose.awaitText(JournalUnreadableCopy.DAMAGED)
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Written again")
        compose.onNodeWithText(JournalUnreadableCopy.REPLACE_CONFIRM).performScrollTo().performClick()
        compose.awaitText(JournalUnreadableCopy.REPLACE_TITLE)
        Assert.assertEquals(0, writes("POST", "cycle-logs").size)
        compose.onAllNodesWithText(JournalUnreadableCopy.REPLACE_CONFIRM).onLast().performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); writes("POST", "cycle-logs").size == 1 }
        val json = JsonParser.parseString(writes("POST", "cycle-logs").single().third).asJsonObject
        Assert.assertTrue(json["replace_unreadable"].asBoolean)
        Assert.assertEquals("r1", json["expected_updated_at"].asString)
        Assert.assertEquals("Written again", json["notes"].asString)
    }

    /** The form empties with the day: what is typed before the list is read again is a new day's. */
    private fun deletedDayLeavesAnEmptyForm(typedBefore: Boolean, delete: () -> Unit, status: Int = 204) {
        val otherDay = damagedDay.replace("c1", "c9").replace("08-30", "08-29").replace("[]", "[\"other day\"]").replace(",\"unreadable\":\"damaged\"", "")
        api.on("$base/cycle-logs", "[$damagedDay]")
        api.onMethod("$base/cycle-logs", "POST", entry, 200)
        val read = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("$base/cycle-logs/c1", "DELETE") {
            api.onMethodResponse("$base/cycle-logs", "GET") {
                read.await(20, java.util.concurrent.TimeUnit.SECONDS)
                okhttp3.mockwebserver.MockResponse().setHeader("content-type", "application/json").setBody("[$otherDay]")
            }
            okhttp3.mockwebserver.MockResponse().setResponseCode(status)
                .apply { if (status == 404) setHeader("content-type", "application/json").setBody("""{"detail":"not found"}""") }
        }
        open()
        compose.awaitText(JournalUnreadableCopy.DAMAGED)
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        if (typedBefore) compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Typed before")
        try {
            delete()
            compose.onNodeWithText("Delete day").performClick()
            compose.awaitText("Save day")
            compose.onNodeWithText("Typed before").assertDoesNotExist()
            compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Typed after")
        } finally { read.countDown() }
        compose.awaitText("other day")
        compose.onNodeWithText("Save day").performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); writes("POST", "cycle-logs").size == 1 }
        val json = JsonParser.parseString(writes("POST", "cycle-logs").single().third).asJsonObject
        Assert.assertEquals("Typed after", json["notes"].asString)
        Assert.assertFalse(json.has("expected_updated_at"))
        Assert.assertFalse(json.has("replace_unreadable"))
    }
    /** Typed while the day's first read was still on its way, so the form never held the day. */
    @Test fun deletingADayTypedOverBeforeItWasReadLeavesAnEmptyForm() {
        val read = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("$base/cycle-logs", "GET") {
            read.await(20, java.util.concurrent.TimeUnit.SECONDS)
            okhttp3.mockwebserver.MockResponse().setHeader("content-type", "application/json").setBody("[$damagedDay]")
        }
        api.onMethodResponse("$base/cycle-logs/c1", "DELETE") {
            api.onMethodResponse("$base/cycle-logs", "GET") {
                okhttp3.mockwebserver.MockResponse().setHeader("content-type", "application/json").setBody("[]")
            }
            okhttp3.mockwebserver.MockResponse().setResponseCode(204)
        }
        try {
            open()
            compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
            compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Typed before")
        } finally { read.countDown() }
        compose.awaitText(JournalUnreadableCopy.DAMAGED)
        compose.awaitText("Typed before")
        deleteListed()
        compose.onNodeWithText("Delete day").performClick()
        compose.awaitText("No entries yet — log a day above to get started.")
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Typed before").fetchSemanticsNodes().isEmpty() }
    }

    /** A reviewed capture builds on the saved day, so the list doesn't delete that day under it. */
    @Test fun theListKeepsADayWhoseRefusedCaptureIsOpen() {
        api.on("$base/cycle-logs", revised("Server note", "r2"))
        api.onMethod("$base/cycle-logs", "POST", entry, 200)
        val vault = com.dossiermd.data.offline.OfflineVault(temp.root) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        open(repo = repo) {
            vault.setActiveScope("user-1", FAMILY_ID)
            kotlinx.coroutines.runBlocking { repo.offlineQueue()!!.enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite(
                idempotencyKey = "refused-day", kind = "cycle_log", familyId = FAMILY_ID, pathSuffix = "cycle-logs",
                bodyJson = """{"member_id":"mem-1","logged_on":"2026-08-30","symptoms":[],"notes":"My capture","exclude_from_processing":true,"expected_updated_at":"r1"}""",
                capturedAtEpochMs = 1L, failureStatus = 409)) }
        }
        compose.awaitText("Review day")
        compose.onNodeWithText("Review day").performScrollTo().performClick()
        compose.awaitText("My capture")
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("My longer capture")
        deleteListed()
        compose.onNodeWithText("Delete day").performClick()
        compose.awaitText(CYCLE_DAY_ENTRY_OPEN)
        compose.onNodeWithText("Delete day").assertDoesNotExist()
        Assert.assertTrue(writes("DELETE", "cycle-logs/c1").isEmpty())
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); writes("POST", "cycle-logs").size == 1 }
        val json = JsonParser.parseString(writes("POST", "cycle-logs").single().third).asJsonObject
        Assert.assertEquals("My longer capture", json["notes"].asString)
        Assert.assertEquals("r2", json["expected_updated_at"].asString)
        Assert.assertTrue(json["exclude_from_processing"].asBoolean)
    }

    /** An unconfirmed save holds its own day only. */
    @Test fun theListKeepsADayWithAnUnconfirmedSaveAndDeletesAnother() {
        val other = damagedDay.replace("c1", "c9").replace("08-30", "08-29").replace(",\"unreadable\":\"damaged\"", "")
        api.on("$base/cycle-logs", "[$entry,$other]")
        api.onMethod("$base/cycle-logs", "POST", "{}", 503)
        api.onMethodResponse("$base/cycle-logs/c9", "DELETE") { okhttp3.mockwebserver.MockResponse().setResponseCode(204) }
        open()
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onAllNodesWithContentDescription("Delete entry").onFirst().performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.awaitText(CYCLE_DAY_ENTRY_OPEN)
        Assert.assertTrue(writes("DELETE", "cycle-logs/c1").isEmpty())
        compose.onAllNodesWithContentDescription("Delete entry").onLast().performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); writes("DELETE", "cycle-logs/c9").size == 1 }
    }

    /** The held save's form is not the deleted day's: a later refusal still shows what was typed. */
    @Test fun deletingAnotherOpenDayKeepsTheHeldForm() {
        val other = damagedDay.replace("c1", "c9").replace("08-30", "08-29").replace(",\"unreadable\":\"damaged\"", "")
        api.on("$base/cycle-logs", "[$entry,$other]")
        api.onMethod("$base/cycle-logs", "POST", "{}", 429)
        api.onMethodResponse("$base/cycle-logs/c9", "DELETE") { okhttp3.mockwebserver.MockResponse().setResponseCode(204) }
        open()
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Typed for the 30th")
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        compose.awaitText("Retry")
        val rows = { compose.onAllNodes(hasText(fmtDate("2026-08-29"), substring = false) and hasClickAction()) }
        rows().onLast().performScrollTo().performClick()
        compose.onAllNodesWithContentDescription("Delete entry").onLast().performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); writes("DELETE", "cycle-logs/c9").size == 1 }
        compose.onAllNodes(hasText(fmtDate("2026-08-30"), substring = false) and hasClickAction()).onLast().performScrollTo().performClick()
        api.onMethod("$base/cycle-logs", "POST", "{}", 422)
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); writes("POST", "cycle-logs").size == 2 }
        compose.awaitText("Update day")
        compose.onNodeWithText("Typed for the 30th").assertExists()
    }

    private val clearDay = { compose.onNodeWithText("Clear this day").performScrollTo().performClick(); Unit }
    private val deleteListed = { compose.onNodeWithContentDescription("Delete entry").performScrollTo().performClick(); Unit }
    @Test fun aClearedDayLeavesAnEmptyForm() = deletedDayLeavesAnEmptyForm(typedBefore = true, clearDay)
    @Test fun clearingADayThatIsAlreadyGoneLeavesAnEmptyForm() = deletedDayLeavesAnEmptyForm(typedBefore = true, clearDay, status = 404)
    @Test fun clearingAnUntouchedDayLeavesAnEmptyForm() = deletedDayLeavesAnEmptyForm(typedBefore = false, clearDay)
    @Test fun deletingTheOpenDayFromTheListLeavesAnEmptyForm() = deletedDayLeavesAnEmptyForm(typedBefore = true, deleteListed)
    @Test fun deletingAListedDayThatIsAlreadyGoneLeavesAnEmptyForm() = deletedDayLeavesAnEmptyForm(typedBefore = true, deleteListed, status = 404)

    @Test fun aDamagedDayIsDeletedOnPurposeAndALockedOneIsOnlyListed() {
        api.on("$base/cycle-logs", "[$damagedDay]")
        val asked = java.util.concurrent.CopyOnWriteArrayList<String?>()
        api.onMethodResponse("$base/cycle-logs/c1", "DELETE") { request ->
            asked += request.requestUrl!!.queryParameter("expected_updated_at")
            api.on("$base/cycle-logs", "[${damagedDay.replace("\"damaged\"", "\"locked\"").replace("\"c1\"", "\"c2\"")}]")
            okhttp3.mockwebserver.MockResponse().setResponseCode(204)
        }
        open()
        compose.awaitText(JournalUnreadableCopy.DAMAGED)
        compose.onNodeWithContentDescription("Delete entry").performScrollTo().performClick()
        compose.awaitText(CYCLE_DAMAGED_DELETE)
        compose.onNodeWithText("Delete day").performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); asked.size == 1 }
        Assert.assertEquals(listOf<String?>("r1"), asked.toList())
        compose.awaitText(JournalUnreadableCopy.LOCKED)
        compose.onNodeWithContentDescription("Delete entry").assertDoesNotExist()
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Update day").assertIsNotEnabled()
        compose.onNodeWithText("Clear this day").assertDoesNotExist()
    }

    /** The phone's list was older than the damage: the refusal shows the day as it is now, although
     *  its revision never moved, and the next save asks. */
    @Test fun aDayFoundDamagedOnSaveIsShownAndAskedAboutNext() {
        api.on("$base/cycle-logs", "[${entry.replace("\"r0\"", "\"r1\"")}]")
        api.onMethodResponse("$base/cycle-logs", "POST") {
            api.on("$base/cycle-logs", "[$damagedDay]")
            okhttp3.mockwebserver.MockResponse().setResponseCode(409).setHeader("content-type", "application/json")
                .setBody("""{"detail":{"code":"cycle_day_unreadable","message":"${JournalUnreadableCopy.REFUSED}"}}""")
        }
        open()
        compose.awaitText("Private")
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Changed")
        compose.onNodeWithText("Update day").performScrollTo().performClick()
        compose.awaitText(JournalUnreadableCopy.REFUSED)
        compose.awaitText(JournalUnreadableCopy.REPLACE_CONFIRM)
        Assert.assertFalse(JsonParser.parseString(writes("POST", "cycle-logs").single().third).asJsonObject.has("replace_unreadable"))
    }

    /** The form shows the person's own refused capture, so clearing must show the saved day first. */
    @Test fun clearingWhileReviewingARefusedCaptureShowsTheSavedDayFirst() {
        api.on("$base/cycle-logs", revised("Server note", "r2"))
        val asked = java.util.concurrent.CopyOnWriteArrayList<String?>()
        api.onMethodResponse("$base/cycle-logs/c1", "DELETE") { request ->
            asked += request.requestUrl!!.queryParameter("expected_updated_at")
            okhttp3.mockwebserver.MockResponse().setResponseCode(204)
        }
        val vault = com.dossiermd.data.offline.OfflineVault(temp.root) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        open(repo = repo) {
            vault.setActiveScope("user-1", FAMILY_ID)
            kotlinx.coroutines.runBlocking { repo.offlineQueue()!!.enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite(
                idempotencyKey = "refused-day", kind = "cycle_log", familyId = FAMILY_ID, pathSuffix = "cycle-logs",
                bodyJson = """{"member_id":"mem-1","logged_on":"2026-08-30","symptoms":[],"notes":"My capture","exclude_from_processing":true,"expected_updated_at":"r1"}""",
                capturedAtEpochMs = 1L, failureStatus = 409)) }
        }
        compose.awaitText("Review day")
        compose.onNodeWithText("Review day").performScrollTo().performClick()
        compose.awaitText("My capture")
        // What an update would replace is on screen before anything is saved.
        compose.onNodeWithText(CYCLE_DAY_REPLACES).performScrollTo().assertExists()
        compose.onNodeWithText("Flow: Light").assertExists()
        compose.onNodeWithText("Basal temp: 36.6°C").assertExists()
        compose.onNodeWithText("Notes: Server note").performScrollTo().assertExists()
        compose.capture("cycle-day-review-saved")
        compose.onNodeWithText("Clear this day").performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.awaitText(CYCLE_DAY_DELETE_CONFLICT)
        compose.awaitText("Server note")
        Assert.assertEquals(emptyList<String?>(), asked.toList())
        compose.onNodeWithText("Clear this day").performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); asked.size == 1 }
        Assert.assertEquals(listOf("r2"), asked.toList())
    }

    /** Nothing is replaced on a day nobody saved. */
    @Test fun aRefusedSaveOfAnUnsavedDayShowsNoSavedDay() {
        reviewARefusedCapture()
        compose.onNodeWithText(CYCLE_DAY_REPLACES).assertDoesNotExist()
    }

    /** What a damaged day held can't be listed, so its note stands alone. */
    @Test fun aRefusedSaveOfADamagedDayShowsItsNoteAndNoSavedDay() {
        api.on("$base/cycle-logs", "[$damagedDay]")
        reviewARefusedCapture()
        compose.awaitText(JournalUnreadableCopy.DAMAGED)
        compose.onNodeWithText(CYCLE_DAY_REPLACES).assertDoesNotExist()
    }

    private fun reviewARefusedCapture() {
        val vault = com.dossiermd.data.offline.OfflineVault(temp.root) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        open(repo = repo) {
            vault.setActiveScope("user-1", FAMILY_ID)
            kotlinx.coroutines.runBlocking { repo.offlineQueue()!!.enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite(
                idempotencyKey = "refused-day", kind = "cycle_log", familyId = FAMILY_ID, pathSuffix = "cycle-logs",
                bodyJson = """{"member_id":"mem-1","logged_on":"2026-08-30","symptoms":[],"notes":"My capture","exclude_from_processing":true}""",
                capturedAtEpochMs = 1L, failureStatus = 422)) }
        }
        compose.awaitText("Review day")
        compose.onNodeWithText("Review day").performScrollTo().performClick()
        compose.awaitText("My capture")
    }

    @Test fun deletingAListedDayThatChangedAsksAgainAboutTheNewerDay() {
        api.on("$base/cycle-logs", revised("Retained note", "r1"))
        val asked = dayDeletes { api.on("$base/cycle-logs", revised("Server note", "r2").replace("light", "heavy")) }
        open()
        compose.awaitText("Private")
        compose.onNodeWithContentDescription("Delete entry").performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.awaitText(CYCLE_DAY_DELETE_CONFLICT)
        compose.onNodeWithText("Delete day").assertDoesNotExist()
        compose.awaitText("Heavy")
        compose.onNodeWithContentDescription("Delete entry").performScrollTo().performClick()
        compose.onNodeWithText("Delete day").performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); asked.size == 2 }
        Assert.assertEquals(listOf("r1", "r2"), asked.toList())
    }

    /**
     * The day editor re-seeded its fields from the stored day on EVERY
     * composition entry and on any refetch of that day, so a rotation (CreateFormMemory survives a
     * configuration change by design) or a re-read wiped an unsent draft. It now re-seeds only
     * when the day / review draft / chip changes, or when the stored day first arrives while the
     * fields are untouched. Here the draft survives a rotation whose fresh composition also
     * re-reads the day — with different server content — and the same chip reopening the editor.
     */
    @Test fun anUnsentDayDraftSurvivesRotationAndARefetchOfTheStoredDay() {
        api.on("$base/cycle-logs", "[$entry]")
        val session = testSession(format = AccountFormatPreferences(country = "US", timezone = "UTC"))
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        val restoration = androidx.compose.ui.test.junit4.StateRestorationTester(compose)
        var activity: android.app.Activity? = null
        restoration.setContent {
            val context = androidx.compose.ui.platform.LocalContext.current
            activity = generateSequence(context) { (it as? android.content.ContextWrapper)?.baseContext }
                .filterIsInstance<android.app.Activity>().firstOrNull()
            com.dossiermd.ui.theme.DossierMDTheme { CycleScreen(vm, session, currentDay = day.value) }
        }
        compose.awaitText("Private")
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Notes", substring = false).performScrollTo().performTextReplacement("Unsent draft")
        // Another device changed the stored day; the recreated screen re-reads it.
        api.on("$base/cycle-logs", "[${entry.replace("Retained note", "Server note")}]")
        val reads = api.requests.count { it == "GET $base/cycle-logs" }
        org.robolectric.util.ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", true)
        try { restoration.emulateSavedInstanceStateRestore() }
        finally { org.robolectric.util.ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", false) }
        compose.waitUntil(10_000) { api.requests.count { it == "GET $base/cycle-logs" } > reads }
        compose.waitForIdle()
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.awaitText("Unsent draft")
        compose.onNodeWithText("Server note", substring = false).assertDoesNotExist()
        Assert.assertTrue("nothing was sent", writes("POST", "cycle-logs").isEmpty())
    }

    /**
     * An UNTOUCHED editor re-seeds when the stored day comes back with
     * another device's newer content — Save upserts the whole day, so keeping the stale seed would
     * clobber the newer day. (Round 1 skipped every re-seed once a log had been seen.)
     */
    @Test fun anUntouchedDayEditorReseedsFromAnotherDevicesNewerDay() {
        api.on("$base/cycle-logs", "[$entry]")
        val session = testSession(format = AccountFormatPreferences(country = "US", timezone = "UTC"))
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        val restoration = androidx.compose.ui.test.junit4.StateRestorationTester(compose)
        var activity: android.app.Activity? = null
        restoration.setContent {
            val context = androidx.compose.ui.platform.LocalContext.current
            activity = generateSequence(context) { (it as? android.content.ContextWrapper)?.baseContext }
                .filterIsInstance<android.app.Activity>().firstOrNull()
            com.dossiermd.ui.theme.DossierMDTheme { CycleScreen(vm, session, currentDay = day.value) }
        }
        compose.awaitText("Private")
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNode(hasText("Notes", substring = false) and hasSetTextAction()).assertTextContains("Retained note")
        api.on("$base/cycle-logs", "[${entry.replace("Retained note", "Server note")}]")
        val reads = api.requests.count { it == "GET $base/cycle-logs" }
        org.robolectric.util.ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", true)
        try { restoration.emulateSavedInstanceStateRestore() }
        finally { org.robolectric.util.ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", false) }
        compose.waitUntil(10_000) { api.requests.count { it == "GET $base/cycle-logs" } > reads }
        compose.waitForIdle()
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.awaitText("Server note")
        compose.onNode(hasText("Notes", substring = false) and hasSetTextAction()).assertTextContains("Server note")
    }

    @Test fun failedDayClearRetainsConfirmation() = deleteDay(fromEditor = true)
    @Test fun failedRecentDeleteRetainsConfirmationAtEnlargedText() = deleteDay(fromEditor = false)
    private fun deleteDay(fromEditor: Boolean) {
        api.on("$base/cycle-logs", "[$entry]")
        api.onMethod("$base/cycle-logs/c1", "DELETE", "{}", 503)
        open(if (fromEditor) 1f else 2f)
        compose.awaitText("Private")
        if (fromEditor) {
            compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
            compose.onNodeWithText("Clear this day").performScrollTo().performClick()
        } else compose.onNodeWithContentDescription("Delete entry").performScrollTo().performClick()
        compose.awaitText("Delete this day?")
        compose.onNodeWithText("Delete day", substring = false).performClick()
        compose.awaitText(if (fromEditor) "Couldn't clear this day." else "Couldn't delete this day.")
        compose.onNodeWithText("Delete this day?").assertExists()
        if (!fromEditor) compose.captureDialog("cycle-history-delete-failed-large")
        api.onMethod("$base/cycle-logs/c1", "DELETE", "", 204)
        api.on("$base/cycle-logs", "[]")
        compose.onNodeWithText("Delete day", substring = false).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Delete this day?").fetchSemanticsNodes().isEmpty() }
        compose.awaitText("No entries yet — log a day above to get started.")
        assertSame("DELETE", "cycle-logs/c1")
    }

    @Test fun reminderRetryKeepsOriginalDayAndTimeAndFailedClearKeepsRow() {
        api.onMethod("$base/events", "POST", "{}", 503)
        open()
        compose.onNodeWithText("Cycle tools").performScrollTo().performClick()
        compose.onNodeWithText("Remind me daily").performScrollTo().performClick()
        // A 5xx may hide a committed reminder, so the keyed create reports UNKNOWN, locks
        // the schedule and offers Retry of the frozen create (same key and day) — never a re-tap.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Remind me daily").assertIsNotEnabled()
        compose.runOnIdle { day.value = "2026-08-31" }
        api.onMethod("$base/events", "POST", event, 200, 1200)
        api.on("$base/events", "[$event]")
        compose.onNodeWithText("Retry").performScrollTo().performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Hide cycle tools").assertIsNotEnabled()
        compose.awaitText("Daily at ${fmtTime("20:00")}")
        assertSame("POST", "events")
        val json = JsonParser.parseString(writes("POST", "events").last().third).asJsonObject
        Assert.assertEquals("2026-08-30", json["scheduled_for"].asString)
        Assert.assertEquals("20:00", json["scheduled_time"].asString)
        api.onMethod("$base/events/e1", "DELETE", "{}", 503)
        compose.onNodeWithText("Clear", substring = false).performScrollTo().performClick()
        compose.awaitText("Couldn't remove this reminder.")
        compose.onNodeWithText("Daily at ${fmtTime("20:00")}", substring = true).assertExists()
        api.onMethod("$base/events/e1", "DELETE", "", 204)
        api.on("$base/events", "[]")
        compose.onNodeWithText("Clear", substring = false).performScrollTo().performClick()
        compose.awaitText("Remind me daily")
        assertSame("DELETE", "events/e1")
        // The create's retry re-sent its Idempotency-Key; the card outlived the landed write, so
        // the next reminder it sets is a new create with a new key.
        val first = api.assertOneCreateKey("$base/events")
        compose.onNodeWithText("Remind me daily").performScrollTo().performClick()
        compose.waitUntil(10_000) { api.createKeys("$base/events").size == 3 }
        Assert.assertNotEquals(first, api.createKeys("$base/events").last())
    }

    @Test fun busyReminderUsesTheAccountClockAndKeepsTheCapturedWallClock() {
        val release = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("$base/events", "POST") {
            check(release.await(10, java.util.concurrent.TimeUnit.SECONDS)) { "Cycle reminder response was not released" }
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(event)
        }
        try {
            val vm = open()
            compose.onNodeWithText("Cycle tools").performScrollTo().performClick()
            compose.onNodeWithText("Remind me daily").performScrollTo().performClick()
            // While the keyed create is in flight the (locked) time field shows the captured wall
            // clock in the ACCOUNT's clock style, and follows a style change without changing it.
            val timeIs = { shown: String -> hasContentDescription("Time picker") and hasStateDescription(shown) }
            compose.waitUntil(10_000) { compose.onAllNodes(timeIs("8:00 PM")).fetchSemanticsNodes().isNotEmpty() }
            compose.onAllNodes(timeIs("20:00")).assertCountEquals(0)
            compose.publishTestSession(vm, testSession(format = AccountFormatPreferences(country = "GB", timezone = "UTC")))
            compose.waitUntil(10_000) { compose.onAllNodes(timeIs("20:00")).fetchSemanticsNodes().isNotEmpty() }
            compose.waitUntil(10_000) { writes("POST", "events").isNotEmpty() }
            val json = JsonParser.parseString(writes("POST", "events").single().third).asJsonObject
            Assert.assertEquals("20:00", json["scheduled_time"].asString)
        } finally { release.countDown() }
    }

    @Test fun preferenceFailureKeepsEnteredLengthAndRetriesSameSettings() {
        api.onMethod("$base/cycle-preference", "PUT", "{}", 503)
        open()
        compose.onNodeWithText("Cycle tools").performScrollTo().performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasText("Cycle (days)") and hasSetTextAction() and hasText("28", substring = false))
                .fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithText("Cycle (days)").performScrollTo().performTextReplacement("31")
        compose.onNodeWithText("Save", substring = false).performScrollTo().performClick()
        compose.awaitText("Couldn't save cycle settings.")
        compose.onNode(hasText("Cycle (days)") and hasSetTextAction()).assert(hasText("31", substring = false))
        api.onMethod("$base/cycle-preference", "PUT", """{"member_id":"mem-1","expected_cycle_length":31,"expected_period_length":5,"suppresses_ovulation":false}""", 200, 1200)
        compose.onNodeWithText("Save", substring = false).performScrollTo().performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Saving…").fetchSemanticsNodes().isEmpty() }
        assertSame("PUT", "cycle-preference")
    }
}
