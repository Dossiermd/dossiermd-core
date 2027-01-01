package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * A failed read of today's intake history must not blank the whole dose checklist.
 *
 * Before this fix `ready` (the single flag gating both the "N of M taken" figures and every
 * write) required `todayIntakes` to have succeeded too, so a fresh install's first offline
 * session — or any 5xx on that one endpoint — showed "Today's doses are unavailable… Retry" with
 * NO dose rows at all, even though the regimen list (`supplements`) loaded fine and
 * `logSupplementIntake` would have queued the write regardless. The regimen list is now enough
 * on its own to render the checklist and let logging proceed; only the "N of M taken" figures,
 * which really would be wrong (not merely delayed), stay hidden.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenTodayIntakeReadFailureTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)

    private val medications = """[
      {"id":"alpha","member_id":"mem-1","kind":"medication","active":true,"name":"Alphamed","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning"}]"""

    @Before
    fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        OfflineState.markOnline()
        api = FakeApi()
            .on(
                "$base/members",
                """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""",
            )
            .onQuery("$base/supplements", mapOf("kind" to "medication"), medications)
            // The read this finding is about: today's intake history fails outright (a fresh
            // install's never-vaulted read behaves the same way to the screen).
            .on("$base/supplement-intakes", """{"detail":"boom"}""", 500)
            .on("$base/members/mem-1/trigger-analysis", """{"status":"locked","findings":[]}""")
            .onMethod("$base/supplements/alpha/log", "POST", intake("alpha"))
    }

    @After
    fun teardown() {
        compose.mainClock.autoAdvance = true
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    private fun intake(id: String) =
        """{"id":"srv-$id","supplement_id":"$id","member_id":"mem-1","taken_on":"2026-09-07"}"""

    private fun logsFor(id: String) =
        api.requests.count { it == "POST $base/supplements/$id/log" }

    private fun awaitUndoBar() {
        compose.mainClock.advanceTimeUntil(timeoutMillis = 2_000) {
            compose.onAllNodesWithText("Undo", substring = false).fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test
    fun theHeaderDoesNotCountASkippedDoseAsTaken() {
        api.on("$base/supplement-intakes", "[" + intake("alpha").dropLast(1) + ""","status":"skipped"}]""")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(vm, testSession(), kind = "medication", preselectMemberId = "mem-1", day = day,
                captureInstant = { "2026-09-07T12:00:00Z" })
        }
        compose.awaitText("0 of 1 taken · Maya Ellison")
    }

    @Test
    fun theChecklistStillRendersAndLogsADoseWhenTodaysIntakesFailToLoad() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                preselectMemberId = "mem-1",
                day = day,
                captureInstant = { "2026-09-07T12:00:00Z" },
            )
        }

        // The regression: the row must appear despite the failed read, with an honest note
        // instead of the old dead end, and NOT the "no active doses" empty state either.
        compose.awaitText("Alphamed 10 mg")
        compose.onNodeWithText("Today's taken counts couldn't load", substring = true).assertExists()
        compose.onNodeWithText("Today's doses are unavailable", substring = true).assertDoesNotExist()
        compose.onNodeWithText("No active doses today", substring = true).assertDoesNotExist()
        // The figure that WOULD be wrong (today's count) stays hidden rather than showing "0 of 1".
        compose.onNodeWithText("of 1", substring = true).assertDoesNotExist()

        // The ROW itself must not lie either. Before this change the row's
        // own status still said a plain, confident "Due" — indistinguishable from a regimen that
        // is genuinely, confirmedly due — even though a dose already taken and synced from
        // another device would render exactly the same way here. It must instead carry copy that
        // says the state is unknown, and "Due" must not appear anywhere on screen.
        compose.onNodeWithText("Might already be taken", substring = true).assertExists()
        compose.onNodeWithText("Due", substring = false).assertDoesNotExist()
        // And the single-tap bulk shortcut — the highest-risk surface for this bug, since it
        // would mark every active regimen taken in one go while blind to what is already logged
        // elsewhere — must not be usable while counts are unknown. Per-row logging stays enabled
        // (asserted below): only the bulk affordance is withheld. "Mark all taken" now lives
        // inside the header's kebab; with counts unknown AND Add already
        // in the pinned footer, the kebab has nothing to offer and renders nothing at all —
        // withholding the shortcut even more plainly than a visible-but-disabled button did.
        compose.onNodeWithContentDescription("Medication actions").assertDoesNotExist()
        compose.onNodeWithText("Mark all taken", substring = false).assertDoesNotExist()

        // Logging still works: the write does not depend on the failed read.
        compose.mainClock.autoAdvance = false
        compose.onNodeWithContentDescription("Log dose · Alphamed").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitUntil(20_000) { logsFor("alpha") == 1 }
        compose.waitForIdle()
        assertEquals(1, logsFor("alpha"))
    }
}
