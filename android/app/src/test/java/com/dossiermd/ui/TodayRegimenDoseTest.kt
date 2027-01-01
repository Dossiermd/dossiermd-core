package com.dossiermd.ui

import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.ApiService
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.ui.design.UNDO_WINDOW_MS
import java.time.LocalDate
import java.time.ZoneOffset
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.CompletableDeferred
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

/**
 * One dose state across Today and Regimen, through the REAL shell.
 *
 * Today's Due-now row opens that person's regimen — the designed way from one to the other. Each
 * screen used to hold its own dose state, so the regimen had never heard of a dose ticked on Today:
 * its row read "Due" with a live ring until something re-read, a second tick logged the dose twice,
 * and a write that failed after Today had closed settled into a state nobody showed.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TodayRegimenDoseTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private var previousZone: String? = null
    /** The shell's Regimen reads the device's own day, so Today is handed the same one. */
    private lateinit var day: LocalDate

    @Before fun setup() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        day = LocalDate.now(ZoneOffset.UTC)
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi()
            .on(
                "$base/members",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},
                    {"id":"mem-2","display_name":"Maya Ellison"}]""",
            )
            // Today asks for every kind, Regimen for medications: both land on this list.
            .on(
                "$base/supplements",
                """[{"id":"lis","member_id":"mem-1","kind":"medication","active":true,"name":"Lisinopril","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning"}]""",
            )
            .on("$base/supplement-intakes", "[]")
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/events", "[]")
            .onMethod(
                "$base/supplements/lis/log", "POST",
                """{"id":"srv-lis","supplement_id":"lis","member_id":"mem-1","taken_on":"$day"}""",
            )
    }

    @After fun teardown() {
        compose.mainClock.autoAdvance = true
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = previousZone
    }

    private val repo by lazy { api.repository() }
    /** Released when a test lets the dose write through; complete unless a test holds it. */
    private var writesReleased = CompletableDeferred(Unit)
    private val started = CopyOnWriteArrayList<String>()
    @Volatile private var serverHasTheDose = false

    /**
     * The fake server as a real one behaves: today's intakes include the dose once its write has been
     * ACCEPTED, and not before. A static fixture answers "not taken" after the write, which is a
     * server that lost the dose — and re-arms the ring for a reason that has nothing to do with it.
     */
    private fun wireTheServer() {
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt {
                started += supplementId
                writesReleased.await()
                return raw.logSupplement(familyId, supplementId, idempotencyKey, body).also { serverHasTheDose = true }
            }

            override suspend fun supplementIntakes(
                familyId: String,
                supplementId: String?,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                dayTimezone: String?,
            ): List<SupplementIntakeOut> =
                if (!serverHasTheDose) raw.supplementIntakes(familyId, supplementId, memberId, start, end, limit, dayTimezone)
                else listOf(
                    SupplementIntakeOut(id = "srv-lis", supplement_id = "lis", member_id = "mem-1", taken_on = day.toString(), taken_at = "${day}T08:00:00Z"),
                )
        })
    }

    private fun render() {
        wireTheServer()
        val session = testSession()
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, homeToday = { day })
        }
        compose.waitForIdle()
    }

    private fun ring(name: String) = compose.onNodeWithContentDescription("Log dose · $name")
    private fun rings(name: String) = compose.onAllNodesWithContentDescription("Log dose · $name").fetchSemanticsNodes().size
    private fun logs() = api.requests.count { it == "POST $base/supplements/lis/log" }

    private fun awaitUndoBar() {
        compose.mainClock.advanceTimeUntil(timeoutMillis = 2_000) { compose.countOf("Undo") > 0 }
    }

    /**
     * Pump the looper, the snapshot apply and one frame at a time until [done]. A dose settles on the
     * ViewModel scope, outside the composition (see TodayScreenTest's pump). Paced slower than the
     * wall clock: the regimen's reads land in real time, and a pump that ran the composition clock
     * ahead of them closed the undo window before the rows it is about were even drawn.
     */
    private fun pumpUntil(done: () -> Boolean) = compose.waitUntilShowing(20_000) {
        ShadowLooper.idleMainLooper()
        Snapshot.sendApplyNotifications()
        compose.mainClock.advanceTimeByFrame()
        Thread.sleep(30)
        done()
    }

    /** Tap Today's Lisinopril ROW (not its ring), then the item's own link in the sheet it opens.
     *  That leads to THAT item: the person's regimen on "All regimens" with the row
     *  selected and its history sheet up. Wait through the navigation fade for exactly that, run
     *  [afterTheFade], then close the sheet and switch to the "Today" list, where the dose row lives. */
    private fun openTheRegimenFromToday(afterTheFade: () -> Unit = {}) {
        compose.onNode(hasContentDescription("Lisinopril 10 mg", substring = true) and hasClickAction())
            .performScrollTo().performClick()
        pumpUntil { compose.countOf("Open Lisinopril") == 1 }
        compose.onNodeWithText("Open Lisinopril").performClick()
        pumpUntil { compose.onAllNodesWithTag("regimen-history-lis").fetchSemanticsNodes().isNotEmpty() && compose.countOf("Due now") == 0 &&
            compose.onAllNodesWithTag(DUE_DOSE_SHEET_TAG).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithTag("regimen-item-lis").assertIsSelected()
        afterTheFade()
        compose.onNodeWithContentDescription("Drag handle").performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.Dismiss) { it() }
        // The segmented "Today" comes before the bottom bar's tab of the same name in the tree.
        compose.onAllNodes(hasText("Today", substring = false) and isSelectable())[0].performClick()
        pumpUntil { rings("Lisinopril") == 1 || compose.onAllNodesWithContentDescription("Open Lisinopril").fetchSemanticsNodes().isNotEmpty() }
    }

    @Test fun aDoseTickedOnTodayIsStillInItsWindowOnTheRegimenAndIsWrittenOnce() {
        render()
        compose.awaitText("Lisinopril")
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        openTheRegimenFromToday(afterTheFade = {
            // Today has gone, and the same dose is still in its window — on the regimen's own bar.
            compose.onNodeWithText("Lisinopril marked taken").assertExists()
            compose.onNodeWithText("Undo").assertExists()
        })
        // …and its row, read on the regimen, is guarded: no second dose can be ticked.
        ring("Lisinopril").assertDoesNotExist() // pending completion already shows a tick
        assertEquals("nothing is written inside the window", 0, logs())

        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        // Written once; the re-read then shows it taken, so no ring is left to tick.
        pumpUntil { logs() == 1 && rings("Lisinopril") == 0 }
        compose.waitForIdle()
        assertEquals("one tick, one dose", 1, logs())
    }

    @Test fun undoOnTheRegimenUndoesADoseTickedOnToday() {
        render()
        compose.awaitText("Lisinopril")
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        openTheRegimenFromToday()

        compose.onNodeWithText("Undo").performClick()
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitForIdle()
        assertEquals("an undone dose leaves no write", 0, logs())
        pumpUntil { compose.countOf("Undo") == 0 }
        ring("Lisinopril").assertIsEnabled()
    }

    /**
     * Inside the navigation host a screen's own lifecycle stops when it is navigated away from, and
     * that stop no longer settles the window (the hand-over above). The app going to the background
     * still does, at once: a stopped process can be killed, and the dose lives only in memory.
     */
    @Test fun backgroundingTheAppStillWritesADoseStillInItsWindow() {
        render()
        compose.awaitText("Lisinopril")
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        backgroundTheApp()
        compose.waitUntilShowing(5_000) { ShadowLooper.idleMainLooper(); logs() == 1 }
        assertEquals("written once, without waiting out the window", 1, logs())
    }

    /**
     * The same, during the fade out of Today into a screen with no undo bar. Navigating stops
     * Today's own entry at once, and Today stays composed for the whole fade; backgrounded inside
     * it, that entry has no second stop to give, and a stopped activity's fade never finishes, so
     * the leave never settles it either. Only the ACTIVITY's stop can write the dose before the
     * process may be killed — and the clock stays frozen, so the window closing cannot be what did.
     */
    @Test fun backgroundingTheAppDuringTheFadeOutOfTodayStillWritesTheDose() {
        api.on("$base/sleep-entries", """[{"id":"sl-1","member_id":"mem-1","night_of":"$day","source":"manual","duration_min":372}]""")
        render()
        compose.awaitText("Sleep · last night")
        compose.mainClock.autoAdvance = false
        val ticked = compose.mainClock.currentTime
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()

        // A push to a screen with no undo bar: the day so far's sleep tile. A few frames into the
        // ~700 ms fade, Today — and its bar — are still composed, and nothing has been written.
        compose.onNodeWithText("Sleep · last night").performScrollTo().performClick()
        repeat(3) {
            ShadowLooper.idleMainLooper()
            compose.mainClock.advanceTimeByFrame()
        }
        compose.onNodeWithText("Lisinopril marked taken").assertExists()
        assertEquals("nothing is written inside the window", 0, logs())

        backgroundTheApp()
        compose.waitUntilShowing(5_000) { ShadowLooper.idleMainLooper(); logs() == 1 }
        assertTrue(
            "settled by the backgrounding, not the window (${compose.mainClock.currentTime - ticked} ms)",
            compose.mainClock.currentTime - ticked < UNDO_WINDOW_MS,
        )
        assertEquals("written once", 1, logs())
    }

    /** Home, the power button or Recents: the activity stops with its composition intact. */
    private fun backgroundTheApp() {
        @Suppress("UNCHECKED_CAST")
        val activity = (compose as androidx.compose.ui.test.junit4.AndroidComposeTestRule<*, *>).activityRule
            as androidx.test.ext.junit.rules.ActivityScenarioRule<*>
        activity.scenario.moveToState(androidx.lifecycle.Lifecycle.State.CREATED)
    }

    /** The write outlives Today: it fails once the regimen is shown, and the regimen — the same
     *  person's view — says so. It used to settle into a state no screen showed any more. */
    @Test fun aDoseThatFailsAfterTodayClosedIsReportedOnTheRegimen() {
        api.onMethod("$base/supplements/lis/log", "POST", """{"detail":"Rejected"}""", statusCode = 422)
        writesReleased = CompletableDeferred()
        render()
        compose.awaitText("Lisinopril")
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        // The window closes on Today: the write goes out, and is held on the wire.
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitUntilShowing(5_000) { ShadowLooper.idleMainLooper(); "lis" in started }
        compose.mainClock.autoAdvance = false
        openTheRegimenFromToday()
        ring("Lisinopril").assertDoesNotExist() // pending completion already shows a tick

        writesReleased.complete(Unit)
        pumpUntil { compose.countOf("0 doses saved; 1 couldn't be saved. Check the history before retrying.") == 1 }
        assertEquals(listOf("lis"), started.toList())
        assertEquals(1, logs())
    }
}
