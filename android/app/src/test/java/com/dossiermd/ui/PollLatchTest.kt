package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performTextInput
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.ProcessLifecycleOwner
import com.dossiermd.data.ApiService
import com.dossiermd.data.BreakGlassGrantOut
import com.dossiermd.data.BreakGlassRequestCreate
import com.dossiermd.data.BreakGlassRequestOut
import com.dossiermd.data.ConnectionOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ExportJobOut
import com.dossiermd.data.ExportRequest
import com.dossiermd.data.IntegrationOut
import com.dossiermd.data.offline.OfflinePolicy
import java.io.IOException
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import org.junit.After
import org.junit.Assert.assertEquals
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertFalse
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import retrofit2.HttpException
import retrofit2.Response

/**
 * A poll must be driven by a SETTLED read, never by
 * re-keying the read it is waiting on.
 *
 * Three screens armed their poll delay when a read STARTED and then bumped that read's own key:
 *  - Background exports re-keyed its list every 2.5 s, so on a link slower than that the read was
 *    cancelled before it could answer, never settled and never reached its 20 s deadline — and one
 *    failed read became "no export jobs", which ended the poll and invited a second "Prepare".
 *  - Integrations re-keyed its connection read every 2 s; the cancellation branch writes nothing,
 *    so `loading` stayed true, no stale banner ever appeared and both escapes (pull-to-refresh and
 *    the banner's Retry, each gated on `!loading`) were dead for as long as the network was slow.
 *  - Break-glass polled on a DERIVED key: one failed read emptied the request list, the loop
 *    exited, and the grantee's whole emergency-access section — the countdown, the released link —
 *    disappeared and did not come back.
 *
 * Every read the polls drive goes through [watched], so a test can hold it (a slow network), fail
 * it once, or fail everything (the network is down) without touching the route table's timing.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PollLatchTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val controls = Controls()
    private val process get() = ProcessLifecycleOwner.get().lifecycle as LifecycleRegistry
    private var startedProcess = false

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().strict()
            .on("auth/2fa/status", """{"enabled":false}""")
            .onMethod("auth/step-up", "POST", """{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}""")
        // The polls pause in the background (ProcessLifecycleOwner). Robolectric never runs
        // androidx.startup, so the process sits below STARTED unless the test moves it there.
        if (!process.currentState.isAtLeast(Lifecycle.State.STARTED)) {
            process.handleLifecycleEvent(Lifecycle.Event.ON_START)
            startedProcess = true
        }
    }

    @After fun teardown() {
        controls.gate?.open()
        controls.postGate?.open()
        if (startedProcess) process.handleLifecycleEvent(Lifecycle.Event.ON_STOP)
        ActivePerson.memberId = null
        PendingOAuth.clear()
        OfflineState.markOnline()
        api.stop()
    }

    // --- Background exports ----------------------------------------------------------------

    @Test fun exportsASlowPollDoesNotCancelItsOwnRead() {
        api.on(EXPORTS, job("running"))
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.awaitText("Archive")

        val slow = Gate().also { controls.gate = it }
        compose.waitUntil(10_000) { slow.entered.isCompleted }
        // Four poll intervals, all inside the read's own 20 s deadline.
        advance(4 * EXPORTS_POLL_MS)
        compose.waitForIdle()

        assertFalse("the 2.5 s poll re-keyed and cancelled the read it was waiting on", slow.cancelled)
        assertEquals("a poll must not start while its previous read is in flight", 2, reads(EXPORTS))
    }

    @Test fun exportsAFailedPollDoesNotLatchThePollOff() {
        api.on(EXPORTS, job("running"))
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.awaitText("Archive")

        // The next poll fails; the one after it would find the archive ready.
        controls.failures.add(IOException("network unreachable"))
        api.on(EXPORTS, job("ready"))
        compose.awaitText(EXPORTS_READ_ERROR)
        // The poll after a failure waits the failure backoff, not the healthy 2.5 s.
        advance(POLL_FAILURE_BACKOFF_MS + 1_000)

        compose.waitUntil(15_000) {
            compose.countOfDescription("Download export") > 0
        }
        assertEquals(3, reads(EXPORTS))
    }

    @Test fun exportsAFailedReadSaysSoInsteadOfShowingNoJobs() {
        api.on(EXPORTS, job("running"))
        controls.failures.add(IOException("network unreachable"))
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }

        // Not an empty list: an empty list is what made a user tap "Prepare archive" again, and the
        // server does not dedupe a second pending export.
        compose.awaitText(EXPORTS_READ_ERROR)
        compose.onNodeWithText("Try again", substring = false).assertIsDisplayed().performClick()
        compose.awaitText("Archive")
    }

    @Test fun exportsAFailureStaysSaidWhileTheNextPollIsInFlight() {
        api.on(EXPORTS, job("running"))
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.awaitText("Archive")

        controls.failures.add(IOException("network unreachable"))
        compose.awaitText(EXPORTS_READ_ERROR)
        // The next poll goes out and the link stalls. Until it answers, the last check still
        // FAILED: the retained "running" row is not news that the export is still running.
        val stalled = Gate().also { controls.gate = it }
        advance(POLL_FAILURE_BACKOFF_MS + 1_000)
        compose.waitUntil(10_000) { stalled.entered.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(EXPORTS_READ_ERROR, substring = true).assertExists()
    }

    @Test fun aPrepareIsNotOfferedOverAnUnknownList() {
        api.on(EXPORTS, job("running"))
        // The first read has not answered: whether an export is already being prepared is unknown.
        val slow = Gate().also { controls.gate = it }
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.waitUntil(10_000) { slow.entered.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText("Prepare archive", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Prepare backup", substring = false).assertIsNotEnabled()

        // It fails: still unknown, and the server does not dedupe a pending export.
        controls.gate = null
        controls.failures.add(IOException("network unreachable"))
        slow.open()
        compose.awaitText(EXPORTS_READ_ERROR)
        compose.onNodeWithText("Prepare archive", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Prepare backup", substring = false).assertIsNotEnabled()

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText("Archive")
        compose.waitUntil(10_000) { runCatching { compose.onNodeWithText("Prepare archive", substring = false).assertIsEnabled() }.isSuccess }
    }

    @Test fun aFailedPrepareIsSaidOnScreen() {
        api.on(EXPORTS, "[]")
            .onMethod(EXPORTS, "POST", "{}", statusCode = 503)
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.waitUntil(10_000) { controls.answered.get() >= 1 }
        compose.waitUntil(10_000) { runCatching { compose.onNodeWithText("Prepare archive", substring = false).assertIsEnabled() }.isSuccess }

        // The proof dialog focuses an animated text field; drive its frames explicitly.
        compose.mainClock.autoAdvance = false
        compose.onNodeWithText("Prepare archive", substring = false).performClick()
        compose.awaitUiWithFrames {
            try {
                compose.onNodeWithContentDescription("Current password").assertIsEnabled().assertIsFocused()
                true
            } catch (_: AssertionError) { false }
        }
        compose.onNodeWithText(RECENT_AUTH_TITLE).assertExists()
        compose.onNodeWithContentDescription("Current password").performTextInput("secret")
        compose.awaitUiWithFrames {
            runCatching { compose.onNodeWithContentDescription("Confirm").assertIsEnabled() }.isSuccess
        }
        compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        compose.awaitUiWithFrames { compose.countOf("Couldn't start the archive") > 0 }
        compose.mainClock.autoAdvance = true
        // Re-read either way: a Prepare whose answer was lost may still have started the job.
        compose.waitUntil(10_000) { reads(EXPORTS) >= 2 }
    }

    @Test fun aDoubleTapOnPrepareSendsOnePost() {
        api.on(EXPORTS, "[]")
            .onMethod(EXPORTS, "POST", PREPARED_JOB)
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.waitUntil(10_000) { controls.answered.get() >= 1 }
        compose.waitUntil(10_000) { runCatching { compose.onNodeWithText("Prepare archive", substring = false).assertIsEnabled() }.isSuccess }

        // The POST reached the server and its answer has not come back yet.
        val sending = Gate().also { controls.postGate = it }
        compose.mainClock.autoAdvance = false
        compose.onNodeWithText("Prepare archive", substring = false).performClick()
        compose.awaitUiWithFrames {
            try {
                compose.onNodeWithContentDescription("Current password").assertIsEnabled().assertIsFocused()
                true
            } catch (_: AssertionError) { false }
        }
        compose.onNodeWithText(RECENT_AUTH_TITLE).assertExists()
        compose.onNodeWithContentDescription("Current password").performTextInput("secret")
        compose.awaitUiWithFrames {
            runCatching { compose.onNodeWithContentDescription("Confirm").assertIsEnabled() }.isSuccess
        }
        compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        compose.awaitUiWithFrames { sending.entered.isCompleted && compose.countOf(RECENT_AUTH_TITLE) == 0 }
        compose.mainClock.autoAdvance = true
        compose.onNodeWithText("Prepare archive", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Prepare backup", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        sending.open()
        compose.waitUntil(10_000) { reads(EXPORTS) >= 2 }
        compose.waitForIdle()

        assertEquals("one tap, one export job", 1, api.requests.count { it == "POST $EXPORTS" })
    }

    @Test fun aFailedDeleteIsSaidOnScreen() {
        api.on(EXPORTS, job("ready"))
            .onMethod("$EXPORTS/job-1", "DELETE", "{}", statusCode = 503)
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.awaitText("Archive")

        compose.onAllNodesWithContentDescription("Delete export")[0].performClick()
        compose.onNodeWithText("Delete").performClick()
        compose.awaitText("Could not delete the export.")
        compose.waitUntil(10_000) { reads(EXPORTS) >= 2 }
    }

    @Test fun exportsPollPausesInTheBackground() {
        api.on(EXPORTS, job("running"))
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.awaitText("Archive")

        process.handleLifecycleEvent(Lifecycle.Event.ON_STOP)
        compose.waitForIdle()
        advance(4 * EXPORTS_POLL_MS)
        val polledInBackground = runCatching {
            compose.waitUntil(2_000) { reads(EXPORTS) > 1 }
        }.isSuccess
        assertFalse("a poll the user cannot see is battery and data for nothing", polledInBackground)

        // Back in the foreground the poll resumes on its own. (waitForIdle pumps the main looper
        // so the lifecycle write reaches the composition, as the platform does immediately.)
        process.handleLifecycleEvent(Lifecycle.Event.ON_START)
        compose.waitForIdle()
        advance(EXPORTS_POLL_MS + 500)
        compose.waitUntil(10_000) { reads(EXPORTS) > 1 }
    }

    // --- Integrations ----------------------------------------------------------------------

    @Test fun integrationsDoesNotPollAfterItsDirectRead() {
        ActivePerson.memberId = "mem-1"
        installIntegrations(polar())
        val vm = testViewModel(repository())
        compose.renderScreen { IntegrationsScreen(vm, integrationsSession()) }
        compose.awaitText("active · 0 readings")
        advance(60_000)
        compose.waitForIdle()
        assertEquals(1, reads(INTEGRATIONS))
    }

    @Test fun aRetryDuringAnInFlightReReadSaysChecking() {
        api.on(EXPORTS, job("running"))
        controls.failures.add(IOException("network unreachable"))
        val repo = repository()
        compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", editable = true, onClaimed = {}) }
        compose.awaitText(EXPORTS_READ_ERROR)

        // The re-read goes out and the link stalls. The retained error stays (it is the last
        // SETTLED answer), and its button used to take a tap and silently do nothing.
        val stalled = Gate().also { controls.gate = it }
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.waitUntil(10_000) { stalled.entered.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(EXPORTS_READ_ERROR, substring = true).assertExists()
        compose.onNodeWithText("Checking…", substring = false).assertIsDisplayed().assertIsNotEnabled()
        compose.onNodeWithText("Try again", substring = false).assertDoesNotExist()

        // It settles (failing again): the retry is live once more.
        controls.failures.add(IOException("network unreachable"))
        controls.gate = null
        stalled.open()
        compose.waitUntil(10_000) { compose.countOf("Try again") > 0 }
        compose.onNodeWithText("Try again", substring = false).assertIsEnabled()
        compose.onNodeWithText("Checking…", substring = false).assertDoesNotExist()
    }

    // --- Break-glass (grantee side) --------------------------------------------------------

    @Test fun breakGlassAFailedPollKeepsTheSectionAndDoesNotLatchThePollOff() {
        installBreakGlass(grants = listOf(MAYA_GRANT), outgoing = listOf(request("pending")))
        val repo = repository()
        compose.renderScreen { Column { BreakGlassPanel(repo, testSession(), CONNECTION) } }
        compose.awaitText("Pending until")

        controls.down = true
        advance(BREAK_GLASS_POLL_MS + 1_000)
        compose.waitUntil(10_000) { compose.countOf(BREAK_GLASS_READ_ERROR) > 0 }
        // The section is still there, showing what was last known — the countdown, NOT a
        // "Request" button that would invite a second request for the same person.
        compose.onNodeWithText("Emergency access The Nolans has granted you").assertExists()
        compose.onNodeWithText("Pending until", substring = true).assertExists()
        compose.onNodeWithText("Request", substring = false).assertDoesNotExist()

        // Not latched off: the next poll picks up the release.
        controls.down = false
        api.on(OUTGOING, "[${request("released")}]")
        advance(BREAK_GLASS_POLL_MS + 1_000)
        compose.waitUntil(10_000) { compose.countOf("Open report") > 0 }
    }

    @Test fun breakGlassThePollDoesNotCancelAReadAlreadyInFlight() {
        // The same shape at a 30 s cadence: a read the user started by tapping Request, still in
        // flight on a slow link when the poll's timer — armed at the PREVIOUS read — came due.
        installBreakGlass(grants = listOf(MAYA_GRANT, SAM_GRANT), outgoing = listOf(request("pending")))
        api.onMethod(OUTGOING, "POST", request("pending", id = "req-2", memberId = "mem-8"))
        val repo = repository()
        compose.renderScreen { Column { BreakGlassPanel(repo, testSession(), CONNECTION) } }
        compose.awaitText("Pending until")

        advance(BREAK_GLASS_POLL_MS - 5_000)
        val slow = Gate().also { controls.gate = it }
        compose.onNodeWithText("Request", substring = false).performClick()
        compose.waitUntil(10_000) { slow.entered.isCompleted }
        // Past the old poll's due time, still inside the read's 20 s deadline.
        advance(10_000)
        compose.waitForIdle()

        assertFalse("the poll re-keyed and cancelled a read that was still in flight", slow.cancelled)
    }

    @Test fun breakGlassAFailureStaysSaidWhileTheNextPollIsInFlight() {
        installBreakGlass(grants = listOf(MAYA_GRANT), outgoing = listOf(request("pending")))
        val repo = repository()
        compose.renderScreen { Column { BreakGlassPanel(repo, testSession(), CONNECTION) } }
        compose.awaitText("Pending until")

        controls.failures.add(IOException("network unreachable"))
        advance(BREAK_GLASS_POLL_MS + 1_000)
        compose.awaitText(BREAK_GLASS_READ_ERROR)

        val stalled = Gate().also { controls.gate = it }
        advance(BREAK_GLASS_POLL_MS + 1_000)
        compose.waitUntil(10_000) { stalled.entered.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(BREAK_GLASS_READ_ERROR, substring = true).assertExists()
    }

    @Test fun breakGlassOffersNoRequestWhileTheRequestsAreUnknown() {
        installBreakGlass(grants = listOf(MAYA_GRANT), outgoing = emptyList())
        controls.failures.add(IOException("network unreachable"))
        val repo = repository()
        compose.renderScreen { Column { BreakGlassPanel(repo, testSession(), CONNECTION) } }
        compose.awaitText(BREAK_GLASS_READ_ERROR)

        // The grant is known; whether Maya already has a request is not — and a RELEASED one is
        // not reused by the server, so a Request here could open a second one. Unknown is not
        // "none".
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Request", substring = false).assertDoesNotExist()

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText("Request", substring = false).fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test fun breakGlassRequestIsSentOnceWhileTheFirstIsStillInFlight() {
        installBreakGlass(grants = listOf(MAYA_GRANT, SAM_GRANT), outgoing = listOf(request("pending")))
        api.onMethod(OUTGOING, "POST", request("pending", id = "req-2", memberId = "mem-8"))
        val repo = repository()
        compose.renderScreen { Column { BreakGlassPanel(repo, testSession(), CONNECTION) } }
        compose.awaitText("Pending until")

        // A slow link: the request reached the server and its answer has not come back. Nothing
        // on screen said so, so the natural next move was to tap again. The server returns an
        // existing PENDING request, but its check-then-insert has no lock or unique index, so two
        // requests in flight at once can both be created.
        val sending = Gate().also { controls.postGate = it }
        compose.onNodeWithText("Request", substring = false).performClick()
        compose.waitUntil(10_000) { sending.entered.isCompleted }
        compose.onNodeWithText("Request", substring = false).assertIsNotEnabled().tapEvenIfDisabled()

        // It answers; the re-read that would show Sam's new request is slow too, and the rows it
        // retains do not have that request in them yet.
        val rereading = Gate().also { controls.gate = it }
        sending.open()
        compose.waitUntil(10_000) { rereading.entered.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText("Request", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        compose.waitForIdle()

        assertEquals("one tap, one emergency-access request", 1, api.requests.count { it == "POST $OUTGOING" })
    }

    @Test fun breakGlassRetryReReadsTheGrantsWhileARequestPollIsInFlight() {
        installBreakGlass(grants = listOf(MAYA_GRANT), outgoing = listOf(request("pending")))
        controls.availableFailures.add(IOException("network unreachable"))
        val repo = repository()
        compose.renderScreen { Column { BreakGlassPanel(repo, testSession(), CONNECTION) } }
        compose.awaitText(BREAK_GLASS_READ_ERROR)
        // …and the requests list answered. Nothing on screen shows that (with no grants there are
        // no rows), and the poll is armed only once it has.
        compose.waitUntil(10_000) { controls.answered.get() >= 1 }
        compose.waitForIdle()

        // A request is pending, so the requests poll goes out — and the link stalls.
        val stalled = Gate().also { controls.gate = it }
        advance(BREAK_GLASS_POLL_MS + 1_000)
        compose.waitUntil(10_000) { stalled.entered.isCompleted }

        // What failed is the GRANTS list, which that poll does not re-read: "Try again" has to.
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.waitUntil(20_000) { reads(AVAILABLE) > 1 }
    }

    @Test fun breakGlassPollChecksAtOnceWhenTheAppReturnsAfterItCameDue() {
        installBreakGlass(grants = listOf(MAYA_GRANT), outgoing = listOf(request("pending")))
        val repo = repository()
        compose.renderScreen { Column { BreakGlassPanel(repo, testSession(), CONNECTION) } }
        compose.awaitText("Pending until")

        process.handleLifecycleEvent(Lifecycle.Event.ON_STOP)
        compose.waitForIdle()
        advance(2 * BREAK_GLASS_POLL_MS)
        compose.waitForIdle()
        assertEquals("a poll the user cannot see is battery and data for nothing", 1, reads(OUTGOING))

        // Back after the poll came due: check NOW, not a full interval after the return. The
        // shared poll restarted its clock on every return, so on the veto card a request that
        // arrived while the app was away stayed hidden for another 30 s.
        process.handleLifecycleEvent(Lifecycle.Event.ON_START)
        compose.waitForIdle()
        advance(1_000)
        compose.waitUntil(5_000) { reads(OUTGOING) > 1 }
    }

    // --- Break-glass (owner side: the veto card) -------------------------------------------

    @Test fun incomingCardAFailedPollKeepsTheDeclineControl() {
        api.on(INCOMING, "[${incomingRequest()}]")
        val repo = repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession()) }
        compose.awaitText("The Nolans requested emergency access to Maya Ellison")

        controls.down = true
        advance(BREAK_GLASS_POLL_MS + 1_000)
        compose.waitUntil(10_000) { compose.countOf(INCOMING_READ_ERROR) > 0 }
        // Doing nothing releases. A failed poll must not take the only Decline control with it.
        compose.onNodeWithText("Decline", substring = false).assertIsDisplayed()

        controls.down = false
        api.on(INCOMING, "[]")
        advance(BREAK_GLASS_POLL_MS + 1_000)
        compose.waitUntil(10_000) { compose.countOf("The Nolans requested") == 0 }
    }

    @Test fun incomingCardAFailureWithNoRowsStaysSaidWhileTheNextPollIsInFlight() {
        api.on(INCOMING, "[]")
        controls.failures.add(IOException("network unreachable"))
        val repo = repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession()) }
        compose.awaitText(INCOMING_READ_ERROR)

        // Doing nothing releases. A card that blinks out for the up-to-20 s a re-check can take
        // is a warning the owner may never see.
        val stalled = Gate().also { controls.gate = it }
        advance(BREAK_GLASS_POLL_MS + 1_000)
        compose.waitUntil(10_000) { stalled.entered.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(INCOMING_READ_ERROR, substring = true).assertExists()
    }

    @Test fun incomingCardThePollDoesNotCancelAReadAlreadyInFlight() {
        // The Decline's own re-read, still in flight on a slow link when a poll timer armed at the
        // PREVIOUS read came due: that timer re-keyed the read and cancelled it.
        api.on(INCOMING, "[${incomingRequest()}]")
        api.onMethod("$INCOMING/req-1/veto", "POST", "{}")
        val repo = repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession()) }
        compose.awaitText("The Nolans requested emergency access to Maya Ellison")

        advance(BREAK_GLASS_POLL_MS - 5_000)
        val slow = Gate().also { controls.gate = it }
        compose.onNodeWithText("Decline", substring = false).performClick()
        compose.waitUntil(10_000) { slow.entered.isCompleted }
        // Past the old timer's due time, still inside the read's 20 s deadline.
        advance(10_000)
        compose.waitForIdle()

        assertFalse("the poll re-keyed and cancelled a read that was still in flight", slow.cancelled)
    }

    // --- Harness ---------------------------------------------------------------------------

    /** A real repository whose polled reads pass through [watched]. */
    private fun repository(): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun listExports(familyId: String): List<ExportJobOut> =
                watched { raw.listExports(familyId) }
            override suspend fun integrations(familyId: String): List<IntegrationOut> =
                watched { raw.integrations(familyId) }
            override suspend fun breakGlassOutgoing(connectionId: String, familyId: String): List<BreakGlassRequestOut> =
                watched { raw.breakGlassOutgoing(connectionId, familyId) }
            override suspend fun breakGlassRequests(familyId: String): List<BreakGlassRequestOut> =
                watched { raw.breakGlassRequests(familyId) }
            override suspend fun availableBreakGlass(connectionId: String, familyId: String): List<BreakGlassGrantOut> {
                val rows = raw.availableBreakGlass(connectionId, familyId)
                if (controls.down) throw IOException("network unreachable")
                controls.availableFailures.poll()?.let { throw it }
                return rows
            }
            override suspend fun requestExport(familyId: String, body: ExportRequest, stepUpToken: String?): ExportJobOut {
                val created = raw.requestExport(familyId, body, stepUpToken)
                controls.postGate?.hold()
                return created
            }
            override suspend fun requestBreakGlass(
                connectionId: String,
                familyId: String,
                body: BreakGlassRequestCreate,
            ): BreakGlassRequestOut {
                val created = raw.requestBreakGlass(connectionId, familyId, body)
                controls.postGate?.hold()
                return created
            }
        })
        return repo
    }

    /** The request reaches the server (so it is counted), then the "network" decides. */
    private suspend fun <T> watched(read: suspend () -> T): T {
        val rows = read()
        controls.gate?.hold()
        if (controls.down) throw IOException("network unreachable")
        controls.failures.poll()?.let { throw it }
        controls.answered.incrementAndGet()
        return rows
    }

    /** Advance the composition's virtual clock — the one the polls and `withTimeout` run on. */
    private fun advance(totalMs: Long, stepMs: Long = 500) {
        var advanced = 0L
        while (advanced < totalMs) {
            compose.mainClock.advanceTimeBy(stepMs, ignoreFrameDuration = true)
            ShadowLooper.idleMainLooper(stepMs, TimeUnit.MILLISECONDS)
            advanced += stepMs
        }
    }

    private fun reads(path: String) = api.requests.count { it == "GET $path" }

    private fun androidx.compose.ui.test.junit4.ComposeContentTestRule.countOfDescription(text: String) =
        onAllNodesWithContentDescription(text).fetchSemanticsNodes().size

    private fun installIntegrations(connection: String) {
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Previous person","is_self":true}]""")
            .on("families/$FAMILY_ID/health-sources", "[]")
            .on(INTEGRATIONS, "[$connection]")
    }

    private fun integrationsSession() = testSession().copy(
        featureFlags = listOf("libreview", "withings", "oura", "fitbit", "dexcom", "strava")
            .associate { "integration_$it" to false },
    )

    private fun installBreakGlass(grants: List<String>, outgoing: List<String>) {
        api.on("families/$FAMILY_ID/break-glass-grants", "[]")
            .on(AVAILABLE, grants.joinToString(",", "[", "]"))
            .on(OUTGOING, outgoing.joinToString(",", "[", "]"))
    }

    private class Controls {
        /** Holds every watched read until opened: a network that has not answered yet. */
        @Volatile var gate: Gate? = null
        /** Every read fails while set: the network is down. */
        @Volatile var down = false
        /** Each watched read consumes one: a single failed poll. */
        val failures = ConcurrentLinkedQueue<Throwable>()
        /** The grants read (not a polled read) consumes one: a single failed grants read. */
        val availableFailures = ConcurrentLinkedQueue<Throwable>()
        /** Watched reads that answered: a settle a test can wait for when nothing renders it. */
        val answered = AtomicInteger()
        /** Holds a break-glass request's or a Prepare's ANSWER (the server has it) until opened. */
        @Volatile var postGate: Gate? = null
    }

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        @Volatile var cancelled = false
        private val release = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                release.await()
            } catch (e: CancellationException) {
                cancelled = true
                throw e
            }
        }

        fun open() { release.complete(Unit) }
    }

    private companion object {
        const val EXPORTS = "families/$FAMILY_ID/exports"
        const val INTEGRATIONS = "families/$FAMILY_ID/integrations"
        const val AVAILABLE = "connections/conn-1/break-glass-grants"
        const val OUTGOING = "connections/conn-1/break-glass"
        const val INCOMING = "families/$FAMILY_ID/break-glass-requests"
        const val EXPORTS_POLL_MS = 2_500L
        const val BREAK_GLASS_POLL_MS = 30_000L
        const val EXPORTS_READ_ERROR = "Couldn't check your background exports."
        const val BREAK_GLASS_READ_ERROR = "Couldn't check emergency access just now."
        const val INCOMING_READ_ERROR = "Couldn't check for emergency-access requests."

        val CONNECTION = ConnectionOut(
            id = "conn-1",
            status = "accepted",
            direction = "outgoing",
            other_family_id = "fam-2",
            other_family_name = "The Nolans",
        )

        const val MAYA_GRANT = """{"id":"grant-1","member_id":"mem-9","member_name":"Maya Ellison",""" +
            """"connection_id":"conn-1","sections":[],"delay_hours":24,"include_private":false,""" +
            """"link_expires_days":7,"active":true}"""
        const val SAM_GRANT = """{"id":"grant-2","member_id":"mem-8","member_name":"Sam Ellison",""" +
            """"connection_id":"conn-1","sections":[],"delay_hours":24,"include_private":false,""" +
            """"link_expires_days":7,"active":true}"""

        const val PREPARED_JOB = """{"id":"job-2","kind":"archive","status":"pending",""" +
            """"created_at":"2026-09-23T09:00:00Z"}"""

        fun job(status: String) = """[{"id":"job-1","kind":"archive","status":"$status",""" +
            """"filename":"dossiermd-archive.zip","byte_size":2048,"created_at":"2026-09-23T09:00:00Z"}]"""

        fun polar(lastSynced: String? = null) =
            """{"id":"polar-1","provider":"polar","member_id":"mem-1","member_name":"Previous person", "status":"active","reading_count":0""" +
                (lastSynced?.let { ""","last_synced_at":"$it"""" } ?: "") + "}"

        fun request(status: String, id: String = "req-1", memberId: String = "mem-9") =
            """{"id":"$id","grant_id":"grant-1","member_id":"$memberId","member_name":"Maya Ellison",""" +
                """"status":"$status","veto_deadline":"2026-09-24T09:00:00Z","created_at":"2026-09-23T09:00:00Z"""" +
                (if (status == "released") {
                    ""","emergency":{"request_id":"$id","owner_family_id":"fam-2","epoch":2,"wrapped_share_a":"AA",""" +
                        """"wrapped_share_b_release":"BB","snapshot":{"token":"tok","as_of":"2026-09-23T09:00:00Z",""" +
                        """"expires_at":"2026-10-23T09:00:00Z"}}"""
                } else "") + "}"

        fun incomingRequest() = """{"id":"req-1","grant_id":"grant-1","member_id":"mem-1",""" +
            """"member_name":"Maya Ellison","requester_family_name":"The Nolans","include_private":true,""" +
            """"status":"pending","veto_deadline":"2026-09-24T09:00:00Z","created_at":"2026-09-23T09:00:00Z"}"""
    }
}
