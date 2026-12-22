package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.design.UNDO_WINDOW_MS
import java.time.LocalDate
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import java.util.concurrent.CopyOnWriteArrayList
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

/**
 * The dose transaction and the scope rules behind it.
 *
 * Before this change one in-flight write or one open undo window disabled the WHOLE checklist
 * (`blocked = busy || undo.pending != null`), so marking five doses by swipe cost at least
 * twenty-five seconds and `UndoQueue.arm`'s "a second action displaces the first" was
 * unreachable from the UI. The guard is now per regimen id, and the displaced write runs on the
 * ViewModel scope so leaving the screen cannot cancel a dose the undo bar said was taken.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenChecklistTransactionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)

    private val medications = """[
      {"id":"alpha","member_id":"mem-1","kind":"medication","active":true,"name":"Alphamed","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning"},
      {"id":"beta","member_id":"mem-1","kind":"medication","active":true,"name":"Betamed","dose":20,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"evening"},
      {"id":"selfprivate","member_id":"mem-1","kind":"medication","active":true,"name":"Own private med","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","exclude_from_processing":true},
      {"id":"otherprivate","member_id":"mem-2","kind":"medication","active":true,"name":"Other private med","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","exclude_from_processing":true}]"""

    @Before
    fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        OfflineState.markOnline()
        api = FakeApi()
            .on(
                "$base/members",
                """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},
                    {"id":"mem-2","display_name":"Robert Ellison"}]""",
            )
            .onQuery("$base/supplements", mapOf("kind" to "medication"), medications)
            .on("$base/supplement-intakes", "[]")
            .on("$base/members/mem-1/trigger-analysis", """{"status":"locked","findings":[]}""")
            .onMethod("$base/supplements/alpha/log", "POST", intake("alpha"))
            .onMethod("$base/supplements/beta/log", "POST", intake("beta"))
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

    /** TODAY's intake reads only — `api.requests` records the path with its query string
     *  stripped, and the medication history read (a wider, `start != end`, window) hits the
     *  exact same path, so a plain path count conflates the two. Distinguish by the query
     *  (`start=end=day`, which only today's single-day read carries) off the full request URL. */
    private fun todayIntakeReads() =
        api.requestUrls.count { it.contains("supplement-intakes") && it.contains("start=$day") && it.contains("end=$day") }

    /**
     * The swipeable container for a named dose row. `SwipeRow` exposes its action as a TalkBack
     * custom action, so its presence is also the presence of the swipe affordance — the screen
     * passes no action at all when the row is blocked.
     */
    private fun swipeRow(name: String) = compose.onNode(
        SemanticsMatcher.keyIsDefined(SemanticsActions.CustomActions) and
            hasAnyDescendant(hasContentDescription(name, substring = true)),
        useUnmergedTree = true,
    )

    /** The row's 44dp dose ring — `deferDoses`, the same transaction the swipe arms. */
    private fun ring(name: String) = compose.onNodeWithContentDescription("Log dose · $name")

    private fun awaitUndoBar() {
        compose.mainClock.advanceTimeUntil(timeoutMillis = 2_000) {
            compose.onAllNodesWithText("Undo", substring = false).fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test
    fun twoSwipesInsideOneUndoWindowWriteBothDosesExactlyOnce() {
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
        compose.awaitText("Alphamed 10 mg")

        compose.mainClock.autoAdvance = false
        ring("Alphamed").performScrollTo().performClick()
        awaitUndoBar()

        // The regression: the old guard was `busy || undo.pending != null`, screen-wide, so
        // EVERY other row lost its ring and its swipe for the whole five seconds. Only the
        // regimen with a dose in flight may be blocked.
        ring("Alphamed").assertDoesNotExist() // immediate pending completion replaces the log action
        ring("Betamed").assertIsEnabled()
        swipeRow("Alphamed").assertDoesNotExist()
        swipeRow("Betamed").assertExists()

        ring("Betamed").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true

        compose.waitUntil(20_000) { logsFor("alpha") == 1 && logsFor("beta") == 1 }
        compose.waitForIdle()
        assertEquals("the displaced dose must be written once, not twice", 1, logsFor("alpha"))
        assertEquals(1, logsFor("beta"))
    }

    /**
     * Regression: the second tick got no undo window at all. When the pending
     * write changed, the host's dispose for the DISPLACED write flushed the whole queue — which
     * by then held the new write — so Betamed committed on the next frame and its bar vanished.
     * The twin test above only counted writes after six seconds, where the two orders agree.
     */
    @Test
    fun aSecondTickKeepsItsOwnFullUndoWindowAndCommitsOnceWhenItLapses() {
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
        compose.awaitText("Alphamed 10 mg")

        compose.mainClock.autoAdvance = false
        ring("Alphamed").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.advanceTimeBy(1_000)
        ring("Betamed").performScrollTo().performClick()
        // Past the moment Alphamed's own window would have closed, and short of Betamed's.
        compose.mainClock.advanceTimeBy(UNDO_WINDOW_MS - 500)

        compose.onNodeWithText("Betamed marked taken", substring = false).assertExists()
        compose.onNodeWithText("Alphamed marked taken", substring = false).assertDoesNotExist()
        // The displaced dose commits on its own (the clock is frozen, so nothing else can settle).
        compose.waitUntil(10_000) { logsFor("alpha") == 1 }
        assertEquals("Betamed is still inside its own window", 0, logsFor("beta"))

        compose.mainClock.advanceTimeBy(1_000)
        compose.mainClock.autoAdvance = true
        compose.waitUntil(20_000) { logsFor("beta") == 1 }
        compose.waitForIdle()
        compose.onNodeWithText("Undo", substring = false).assertDoesNotExist()
        assertEquals("the displaced dose is written once", 1, logsFor("alpha"))
        assertEquals("the lapsed window writes its dose once", 1, logsFor("beta"))
    }

    @Test
    fun undoingASecondTickWritesNothingForItAndKeepsTheDisplacedDose() {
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
        compose.awaitText("Alphamed 10 mg")

        compose.mainClock.autoAdvance = false
        ring("Alphamed").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.advanceTimeBy(1_000)
        ring("Betamed").performScrollTo().performClick()
        compose.mainClock.advanceTimeBy(1_000)

        compose.onNodeWithText("Betamed marked taken", substring = false).assertExists()
        compose.onNodeWithText("Undo", substring = false).performClick()
        compose.mainClock.advanceTimeBy(UNDO_WINDOW_MS + 1_000)
        compose.mainClock.autoAdvance = true
        compose.waitUntil(20_000) { logsFor("alpha") == 1 }
        compose.waitForIdle()

        assertEquals("the displaced dose is written once", 1, logsFor("alpha"))
        assertEquals("an undone dose leaves no write behind", 0, logsFor("beta"))
    }

    @Test
    fun leavingTheScreenStillCompletesTheDisplacedDoseWrite() {
        val started = CopyOnWriteArrayList<String>()
        val completed = CopyOnWriteArrayList<String>()
        // Held open until the screen is gone. `await()` is a CANCELLABLE suspension point, so a
        // write bound to the composition's own scope — what `UndoTransaction.kt` warns against —
        // would never get past it, and the dose the undo bar reported would be lost silently.
        val held = kotlinx.coroutines.CompletableDeferred<Unit>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt {
                started += supplementId
                if (supplementId == "alpha") held.await()
                completed += supplementId
                return raw.logSupplement(familyId, supplementId, body = body)
            }
        })
        val vm = testViewModel(repo)
        var mounted by mutableStateOf(true)
        compose.renderScreen {
            if (mounted) {
                SupplementsScreen(
                    vm,
                    testSession(),
                    kind = "medication",
                    preselectMemberId = "mem-1",
                    day = day,
                    captureInstant = { "2026-09-07T12:00:00Z" },
                )
            }
        }
        compose.awaitText("Alphamed 10 mg")

        compose.mainClock.autoAdvance = false
        ring("Alphamed").performScrollTo().performClick()
        awaitUndoBar()
        ring("Betamed").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.autoAdvance = true
        compose.waitUntil(10_000) { started.contains("alpha") }

        // Navigate away while the displaced write is still suspended, and while Betamed's undo
        // window is open: disposing the host flushes it rather than dropping it.
        compose.runOnIdle { mounted = false }
        compose.waitUntil(20_000) { logsFor("beta") == 1 }

        held.complete(Unit)
        compose.waitUntil(20_000) { logsFor("alpha") == 1 }
        compose.waitForIdle()
        assertEquals(listOf("alpha", "beta"), completed.sorted())
        assertEquals(1, logsFor("alpha"))
        assertEquals(1, logsFor("beta"))
    }

    @Test
    fun aRingTapArmsTheUndoWindowRatherThanWritingImmediately() {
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
        compose.awaitText("Alphamed 10 mg")

        compose.mainClock.autoAdvance = false
        compose.onNodeWithContentDescription("Log dose · Alphamed").performScrollTo().performClick()
        awaitUndoBar()
        assertEquals("a pocketable tap must not be the last word", 0, logsFor("alpha"))
        compose.onNodeWithText("Undo", substring = false).performClick()
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitForIdle()

        assertEquals(0, logsFor("alpha"))
        assertTrue(
            "an undone dose must leave no write behind: ${api.requests}",
            api.requests.none { it.startsWith("POST ") },
        )
    }

    /**
     * Regression: `doseLog` (which holds `settledWrites`) is remembered
     * ABOVE `RegimenContent`'s members-read early returns, so it survives a recovery pass through
     * them; `message`, `refresh` and the `LaunchedEffect` bridging the two live BELOW those
     * returns, so a recovery through a failed-then-restored members read tears them down and
     * recreates them fresh. The freshly-recreated effect used to see `settledWrites > 0`
     * unconditionally and replay the stale message plus an extra `supplement-intakes` read —
     * `appliedSettles` (seeded from the CURRENT `settledWrites` at creation) now stops it.
     */
    @Test
    fun recoveringFromAFailedMembersReadDoesNotReplayAStaleDoseMessage() {
        // A definite refusal: a 5xx is a lost answer, HELD with Retry
        // (DoseLogState.RetainedDoses), not counted into the outcome sentence.
        api.onMethod("$base/supplements/alpha/log", "POST", """{"detail":"Rejected"}""", 422)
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
        compose.awaitText("Alphamed 10 mg")

        // Log a dose against the refusal until the failure message shows.
        compose.mainClock.autoAdvance = false
        ring("Alphamed").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        val failureMessage = "0 doses saved; 1 couldn't be saved. Check the history before retrying."
        compose.awaitText(failureMessage)
        assertEquals(1, logsFor("alpha"))
        // The settle's own `refresh++` (a legitimate one, applied while mounted) re-reads
        // today's intakes once; let that request land before taking the baseline below, or it
        // can arrive late and be miscounted as part of the recovery-triggered delta instead.
        compose.waitUntil(5_000) { todayIntakeReads() >= 2 }
        compose.waitForIdle()

        // Change view: the ordinary way to dismiss the message (changeView clears it), before the
        // members read fails.
        compose.onNodeWithText("All regimens", substring = false).performClick()
        compose.onAllNodesWithText(failureMessage, substring = false).assertCountEquals(0)

        val intakeReadsBeforeRecovery = todayIntakeReads()

        // Bump MembersRefresh with members answering 503 until "Couldn't load people." shows.
        api.on("$base/members", "[]", 503)
        compose.runOnIdle { MembersRefresh.bump() }
        compose.awaitText("Couldn't load people.")

        // Restore members and bump again.
        api.on(
            "$base/members",
            """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},
                {"id":"mem-2","display_name":"Robert Ellison"}]""",
        )
        compose.runOnIdle { MembersRefresh.bump() }
        compose.awaitText("Alphamed 10 mg")
        // The one legitimate re-entry read landing...
        compose.waitUntil(5_000) { todayIntakeReads() - intakeReadsBeforeRecovery >= 1 }
        // ...then settle a further beat so a stale-settle replay (the bug this pins) would have
        // time to fire its own extra read before the count below is taken as final.
        compose.waitForIdle()
        compose.mainClock.advanceTimeBy(1_000)
        compose.waitForIdle()

        // The failure message must be absent, and today's intakes read exactly once after
        // re-entry — not replayed by the stale settle's now-fixed extra `refresh++`.
        compose.onAllNodesWithText(failureMessage, substring = false).assertCountEquals(0)
        assertEquals(
            "today's intakes must be read exactly once after re-entry, not replayed by a stale settle",
            1,
            todayIntakeReads() - intakeReadsBeforeRecovery,
        )
    }

    /**
     * Regression: the dose state used to be keyed per scope owner.
     * Switching away closed the undo window and committed the dose on that owner's state; switching
     * back mounted a FRESH state that had never heard of it — the row stayed "Due" and enabled while
     * the write was still on the wire, its settle never re-read the new list, and a second tap logged
     * the dose twice. One state per family keeps the guard and the settle across the round trip.
     */
    @Test
    fun aDoseStillOnTheWireAcrossAScopeSwitchAndBackIsNotLoggedTwice() {
        // The write is HELD until the ring has been checked, so it is still in flight when the scope
        // comes back. A timed server delay (4 s) raced the round trip through two menus: in a loaded
        // whole-suite run the round trip lost, the dose settled first, and the re-read row was —
        // correctly — enabled again, failing a check that was no longer about the switch.
        val release = kotlinx.coroutines.CompletableDeferred<Unit>()
        val started = CopyOnWriteArrayList<String>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt {
                started += supplementId
                release.await()
                return raw.logSupplement(familyId, supplementId, idempotencyKey, body)
            }
        })
        val vm = testViewModel(repo)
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
        compose.awaitText("Alphamed 10 mg")
        compose.mainClock.autoAdvance = false
        ring("Alphamed").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.autoAdvance = true

        // Away to Robert: leaving the scope closes the window, so the dose commits and is on the wire.
        compose.onNodeWithContentDescription("Showing Maya Ellison. Switch person").performClick()
        compose.onNode(hasText("Robert Ellison", substring = false) and hasAnyAncestor(isPopup())).performClick()
        compose.waitUntil(5_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); "alpha" in started }
        // …and straight back to Maya while it is still unanswered, once Robert's scope is drawn (the
        // write now starts the instant the window closes, before his header has composed).
        compose.waitUntil(5_000) {
            compose.onAllNodesWithContentDescription("Showing Robert Ellison. Switch person").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Showing Robert Ellison. Switch person").performClick()
        compose.onNode(hasText("Maya Ellison", substring = false) and hasAnyAncestor(isPopup())).performClick()
        compose.awaitText("Alphamed 10 mg")
        ring("Alphamed").assertDoesNotExist() // immediate pending completion replaces the log action
        assertEquals("the dose is still on the wire", 0, logsFor("alpha"))

        // The server now has the dose; the settle must re-read today's intakes and show it taken.
        val readsBefore = todayIntakeReads()
        api.on(
            "$base/supplement-intakes",
            """[{"id":"srv-alpha","supplement_id":"alpha","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T12:00:00Z"}]""",
        )
        release.complete(Unit)
        // Idle Compose as well as the looper: the settle is a state write, and only a composition
        // pass runs the effect that re-reads. Pumping the looper alone left Robolectric's clock
        // still, so in a loaded run the re-read never came although the dose had settled.
        compose.waitUntil(15_000) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            compose.waitForIdle()
            todayIntakeReads() > readsBefore
        }
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Log dose · Alphamed").fetchSemanticsNodes().isEmpty()
        }
        compose.waitForIdle()
        assertEquals("the round trip must not log the dose twice", 1, logsFor("alpha"))
        assertEquals(listOf("alpha"), started.toList())
    }

    /**
     * The dose state spans scopes (one per family), so a batch's sentence carries whose doses it was
     * about. Maya's dose that fails once the scope has switched to Robert is not his sentence — his
     * list says nothing of it — and it is on Maya's list when her scope is shown again.
     */
    @Test
    fun aDoseOutcomeIsShownOnlyInItsOwnPersonsScope() {
        val failure = "0 doses saved; 1 couldn't be saved. Check the history before retrying."
        // Held until Robert's scope is on screen, so the failure settles while he is the one shown.
        val release = kotlinx.coroutines.CompletableDeferred<Unit>()
        val started = CopyOnWriteArrayList<String>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt {
                started += supplementId
                release.await()
                // A definite refusal (a lost answer is held, not counted).
                throw retrofit2.HttpException(retrofit2.Response.error<String>(422,
                    """{"detail":"Rejected"}""".toResponseBody("application/json".toMediaType())))
            }
        })
        val vm = testViewModel(repo)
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
        compose.awaitText("Alphamed 10 mg")
        compose.mainClock.autoAdvance = false
        ring("Alphamed").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.autoAdvance = true

        // Away to Robert: leaving Maya's scope commits her dose, which is held on the wire.
        compose.onNodeWithContentDescription("Showing Maya Ellison. Switch person").performClick()
        compose.onNode(hasText("Robert Ellison", substring = false) and hasAnyAncestor(isPopup())).performClick()
        compose.waitUntil(5_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); "alpha" in started }
        fun robertsReads() = api.requestUrls.count {
            it.contains("supplement-intakes") && it.contains("member_id=mem-2") && it.contains("start=$day") && it.contains("end=$day")
        }
        compose.waitUntil(5_000) { robertsReads() >= 1 }
        compose.awaitText("Other private med")
        val before = robertsReads()
        release.complete(Unit)
        // It fails while Robert is shown: his list re-reads today's intakes, and says nothing of it.
        compose.waitUntil(10_000) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            compose.waitForIdle()
            robertsReads() > before
        }
        compose.waitForIdle()
        assertEquals("Maya's failure is not Robert's", 0, compose.countOf(failure))

        compose.onNodeWithContentDescription("Showing Robert Ellison. Switch person").performClick()
        compose.onNode(hasText("Maya Ellison", substring = false) and hasAnyAncestor(isPopup())).performClick()
        compose.awaitText(failure)
    }

    @Test
    fun everyoneShowsTheSignedInPersonsOwnPrivateRegimenAndNobodyElses() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                day = day,
                captureInstant = { "2026-09-07T12:00:00Z" },
            )
        }
        compose.awaitText("Alphamed 10 mg")

        // Everyone is the DEFAULT medication scope: a medication the owner marked "Keep
        // private" must not disappear from the list they come back to. Another person's
        // private regimen still stays hidden.
        compose.onNodeWithText("Own private med", substring = true).assertExists()
        compose.onNodeWithText("Other private med", substring = true).assertDoesNotExist()
        // …and it is counted: three of the owner's own doses are due, none of mem-2's.
        compose.onNodeWithText("0 of 3 taken · everyone", substring = false).assertExists()
    }

    @Test
    fun tappingATodayRowOpensItsDetailWithEveryManagementActionInView() {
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
        compose.awaitText("Alphamed 10 mg")
        // The row itself, not the ring button inside it ("Log dose · Alphamed").
        compose.onNode(
            hasContentDescription("Alphamed 10 mg", substring = true) and hasClickAction(),
        ).performClick()

        // No performScrollTo: on a phone the detail is its own page, not a card appended
        // under the adherence chart where nothing said it had opened.
        compose.awaitText("Regimen details")
        compose.onNodeWithText("Edit", substring = false).assertIsDisplayed()
        compose.onNodeWithText("History", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Delete", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Log dose", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Betamed 20 mg", substring = false).assertDoesNotExist()
    }

    @Test
    fun theAddFormUsesTheSessionsPrivacyDefaultInsteadOfBlockingOnUsage() {
        // The form used to disable its primary action until an unbounded GET /usage answered —
        // on a network that associates but does not route, that is the OkHttp connect wait with
        // a dead "Add" button. The unit's default already came down with the session at
        // sign-in, so the form must not ask again; this endpoint answers the OPPOSITE value, so
        // a form that still read it would show the wrong privacy state as well as stall.
        api.on("$base/usage", """{"default_private":true}""")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(
                vm,
                testSession(usage = UsageOut(default_private = false)),
                kind = "medication",
                preselectMemberId = "mem-1",
                day = day,
                captureInstant = { "2026-09-07T12:00:00Z" },
            )
        }
        compose.awaitText("Alphamed 10 mg")
        compose.onNodeWithText("Add medication", substring = false).performClick()
        compose.awaitText("Custom")

        compose.onNode(
            hasText("Add medication", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
        ).assertIsNotEnabled() // no name yet — disabled by validation, not by a pending read
        compose.onNode(
            hasText("Custom", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.onNode(
            hasText("Name", substring = false) and
                SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.EditableText) and
                hasAnyAncestor(isDialog()),
        ).performTextInput("Ramipril")
        compose.toggleDoseNotKnown()
        compose.onNode(
            hasText("Add medication", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
        ).assertIsEnabled()
        compose.onNodeWithContentDescription("Keep private").assertIsOff()
        assertTrue(
            "the form must not fetch /usage when the session already carries the default: ${api.requests}",
            api.requests.none { it.endsWith("/usage") },
        )
    }
}
