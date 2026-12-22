package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.notify.RouteRecorder
import com.google.gson.Gson
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

/**
 * Keep mounted history and drafts through connectivity changes. An offline-first hub
 * promotes to history only by an explicit action after reconnecting, outside an active editor.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ExerciseOfflineTransitionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 6)
    private val gson = Gson()
    private val context get() = RuntimeEnvironment.getApplication()

    @Before fun setup() {
        PendingTrackStore.key = { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context); PendingTrackStore.clear(context) }
        RouteRecorder.discard()
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
        api.on("$base/workout-sessions", gson.toJson(listOf(
            WorkoutSessionOut("strength", "mem-1", "2026-09-01", duration_min = 58.0))))
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
        api.on("$base/exercise-catalog", "[]")
        api.on("$base/events", "[]")
        api.on("$base/measurements", "[]")
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context); PendingTrackStore.clear(context) }
        RouteRecorder.discard()
    }

    @Test fun losingSignalAfterMountRetainsTheLoadedHubAcrossTwoConnectivityCycles() {
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        // The full hub is up first: history, analytics and the disclosure.
        compose.awaitText("Workouts, goals & details")
        compose.waitUntil(20_000) { compose.countOf("Loading training history…") == 0 }
        compose.shows("Start workout")

        repeat(2) {
            compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L) }
            compose.onNodeWithText("Workouts, goals & details", substring = true).assertExists()
            compose.onNodeWithText("Workout history and analytics need a connection.").assertDoesNotExist()
            compose.runOnIdle { OfflineState.markOnline() }
            compose.shows("Start workout")
        }
    }

    @Test fun offlineFirstHubOffersHistoryAfterReconnect() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Workout history and analytics need a connection.")
        // History is not cached, so promotion is available only once connected.
        compose.onNodeWithText("Show history", substring = false).assertDoesNotExist()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Show history", substring = false).assertExists().performClick()
        compose.awaitText("Workouts, goals & details")
    }

    @Test fun mountedWorkoutDraftSurvivesTwoConnectivityCycles() {
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Start workout")
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Workout name").performTextInput("Unsent walking draft")
        repeat(2) {
            compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L) }
            compose.onNodeWithText("Unsent walking draft").assertExists()
            compose.runOnIdle { OfflineState.markOnline() }
            compose.onNodeWithText("Unsent walking draft").assertExists()
        }
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    @Test fun offlineFirstDraftSurvivesReconnectUntilExplicitDiscardThenHistoryOpens() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Log workout")
        compose.onNodeWithText("Log workout", substring = false).performClick()
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Workout name").performTextInput("Offline-first draft")
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Offline-first draft").assertExists()
        compose.onNodeWithContentDescription("Close the workout editor").performClick()
        compose.onNodeWithText("Discard workout", substring = false).performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Log a workout", substring = false).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Show history", substring = false).performClick()
        compose.awaitText("Workouts, goals & details")
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    /**
     * A quick-add intent taken while the profile gate is still up must not survive it. The
     * consumption moved above the gates, so PendingAdd is cleared exactly once, by this screen.
     */
    @Test fun aQuickAddWorkoutIntentIsConsumedOnceAndOpensTheLogger() {
        PendingAdd.target = "workout"
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.waitUntil(10_000) { PendingAdd.target == null }
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasText("Log a workout") and hasAnyAncestor(isDialog())).assertExists()
        Assert.assertNull(PendingAdd.target)
    }

    @Test fun activeGpsRecorderKeepsLocalControlsAcrossConnectivityDropAndStashesBeforeClosing() {
        RouteRecorder.begin("mem-1")
        val points = listOf(RoutePoint(51.0, -0.1, t = 1000.0), RoutePoint(51.001, -0.1, t = 1060.0))
        RouteRecorder.points.addAll(points)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "cardio", todayDate = day) }
        compose.awaitText("Pause")
        compose.runOnIdle { OfflineState.markOffline(1L) }
        compose.onNodeWithText("Pause", substring = false).assertIsEnabled().performScrollTo().performClick()
        Assert.assertTrue(RouteRecorder.paused)
        compose.onNodeWithText("Resume", substring = false).assertIsEnabled().performClick()
        Assert.assertFalse(RouteRecorder.paused)
        compose.onNodeWithText("Discard recording", substring = false).assertIsEnabled()
        compose.onNodeWithText("Finish & keep on device", substring = false).assertIsEnabled().performClick()
        compose.awaitText("Discard track")
        Assert.assertFalse(RouteRecorder.recording)
        Assert.assertEquals(points, runBlocking { PendingTrackStore.load(context) }?.points)
        compose.onNodeWithText("Retry save", substring = false).assertIsNotEnabled()
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
        compose.onNodeWithText("Discard track", substring = false).performClick()
        compose.awaitText("Start recording")
        compose.onNodeWithText("Start recording", substring = false).assertIsNotEnabled()
        Assert.assertNull(runBlocking { PendingTrackStore.load(context) })
    }

    // --- the app closed while recording ---------------------------------------------------------

    private val runPoints = listOf(RoutePoint(51.0, -0.1, t = 1_788_000_000.0), RoutePoint(51.001, -0.1, t = 1_788_000_060.0))

    /** A recording with a checkpoint on disk, then the process dying: memory is gone. */
    private fun recordThenDie(activity: String = "cycling", memberId: String = "mem-1") {
        RouteRecorder.begin(memberId, activity)
        RouteRecorder.points.addAll(runPoints)
        runBlocking { PendingTrackStore.checkpoint(context) }
        RouteRecorder.discard()
    }

    @Test fun aRecordingCutShortIsOfferedOnReopenAndCanBeDiscarded() {
        recordThenDie()
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "cardio", todayDate = day) }
        // Offered without opening the disclosure by hand.
        compose.awaitText("The app closed while recording.")
        compose.onNodeWithText("Save track", substring = false).assertIsEnabled()
        val kept = runBlocking { PendingTrackStore.load(context) }!!
        Assert.assertEquals(runPoints, kept.points)
        Assert.assertEquals("cycling", kept.activity)
        Assert.assertEquals("2026-08-29T10:41:00Z", kept.endedAt)
        compose.onNodeWithText("Discard track", substring = false).performScrollTo().performClick()
        compose.awaitText("Start recording")
        Assert.assertNull(runBlocking { PendingTrackStore.load(context) })
    }

    @Test fun aRecordingCutShortIsSavedAsTheActivityAndDayItWasRecorded() {
        recordThenDie()
        val startMs = runBlocking { PendingTrackStore.load(context) }!!.startMs
        var sent = ""
        api.onMethodResponse("$base/workout-sessions", "POST") { request ->
            sent = request.body.clone().readUtf8()
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody("""{"id":"saved-1"}""")
        }
        val repo = api.repository()
        runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "cardio", todayDate = day) }
        compose.awaitText("Save track")
        compose.onNodeWithText("Save track", substring = false).performScrollTo().performClick()
        compose.waitUntil(20_000) { runBlocking { PendingTrackStore.load(context) } == null }
        Assert.assertTrue(sent, "\"activity_type\":\"cycling\"" in sent)
        Assert.assertTrue(sent, "\"performed_on\":\"${todayAt(startMs, DateFormatPrefs.context)}\"" in sent)
    }

    @Test fun aRouteRecordedForSomeoneElseIsNotSavedToThePersonOnScreen() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"},{"id":"mem-2","display_name":"Tom Ellison"}]""")
        recordThenDie(memberId = "mem-2")
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "cardio", todayDate = day) }
        compose.awaitText("This route was recorded for Tom Ellison. Switch to that person to save it.")
        compose.onNodeWithText("Save track", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Discard track", substring = false).assertIsEnabled()
    }

    @Test fun aFinishedTrackIsKeptEvenWhenTheOldKeyNoLongerWorks() = runBlocking {
        val finished = PendingTrackData(runPoints, 1L, "2026-08-29T10:42:00Z", memberId = "mem-1")
        val good = PendingTrackStore.key
        PendingTrackStore.key = {
            PendingTrackStore.key = good
            throw com.dossiermd.data.offline.DeviceKeyUnavailableException()
        }
        PendingTrackStore.save(context, finished)
        Assert.assertEquals(finished, PendingTrackStore.load(context))
    }

    @Test fun aSignOutWhileAFinishedTrackIsSealedLeavesNothingBehind() = runBlocking {
        val good = PendingTrackStore.key
        PendingTrackStore.key = {
            PendingTrackStore.key = good
            runBlocking { LocalPhi.clearAll(context) }
            throw java.security.ProviderException("the key is gone")
        }
        val saved = runCatching { PendingTrackStore.save(context, PendingTrackData(runPoints, 1L, "2026-08-29T10:42:00Z", memberId = "mem-1")) }
        Assert.assertTrue(saved.exceptionOrNull() is java.security.ProviderException)
        Assert.assertNull(PendingTrackStore.load(context))
    }

    @Test fun aRouteThePhoneCannotKeepIsStillUploadedOnFinish() {
        RouteRecorder.begin("mem-1")
        RouteRecorder.points.addAll(runPoints)
        PendingTrackStore.key = { throw java.security.ProviderException("no Keystore") }
        val uploads = java.util.concurrent.atomic.AtomicInteger()
        api.onMethodResponse("$base/workout-sessions", "POST") {
            uploads.incrementAndGet()
            okhttp3.mockwebserver.MockResponse().setResponseCode(500)
        }
        val repo = api.repository()
        runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "cardio", todayDate = day) }
        compose.awaitText("Finish & save")
        compose.onNodeWithText("Finish & save", substring = false).performScrollTo().performClick()
        // The upload failed too: the route is still on screen to retry.
        compose.awaitText("Save track")
        compose.waitUntil(10_000) { uploads.get() == 1 }
    }

    /** A checkpoint starts on Main but must finish without it: a sign-out can hold Main up while it
     *  waits for the same store. */
    @Test fun aCheckpointIsWrittenWhileTheMainThreadIsBusy() {
        RouteRecorder.begin("mem-1")
        RouteRecorder.points.addAll(runPoints)
        val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Main)
        scope.launch(start = kotlinx.coroutines.CoroutineStart.UNDISPATCHED) { PendingTrackStore.checkpoint(context) }
        // This test runs on Main and never lets its looper turn.
        val deadline = System.nanoTime() + 10_000_000_000
        while (runBlocking { PendingTrackStore.load(context) } == null && System.nanoTime() < deadline) Thread.sleep(10)
        Assert.assertEquals(runPoints, runBlocking { PendingTrackStore.load(context) }?.points)
        scope.cancel()
    }

    @Test fun discardingARunningRecordingDeletesItsCheckpoint() {
        RouteRecorder.begin("mem-1")
        RouteRecorder.points.addAll(runPoints)
        runBlocking { PendingTrackStore.checkpoint(context) }
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "cardio", todayDate = day) }
        compose.awaitText("Discard recording")
        compose.onNodeWithText("Discard recording", substring = false).performScrollTo().performClick()
        compose.awaitText("Start recording")
        Assert.assertNull(runBlocking { PendingTrackStore.load(context) })
    }

    @Test fun aKeptRouteThatCannotBeOpenedSaysSoInsteadOfOfferingANewRecording() {
        recordThenDie()
        PendingTrackStore.key = { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 8 }, "AES") }
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "cardio", todayDate = day) }
        compose.awaitText("it can't be opened right now")
        compose.onNodeWithText("Start recording", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Discard track", substring = false).performScrollTo().performClick()
        compose.awaitText("Start recording")
    }

    @Test fun aLateCheckpointNeverReplacesTheFinishedTrackOrBringsBackADiscardedOne() = runBlocking {
        RouteRecorder.begin("mem-1")
        RouteRecorder.points.addAll(runPoints)
        val finished = PendingTrackData(runPoints, RouteRecorder.startedAtMs, "2026-08-29T10:42:00Z")
        // Each hook runs while the checkpoint is being sealed: after it read the recorder, before
        // it writes.
        fun during(block: () -> Unit) {
            val real = javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES")
            PendingTrackStore.key = { PendingTrackStore.key = { real }; block(); real }
        }
        during { RouteRecorder.closing = true; runBlocking { PendingTrackStore.save(context, finished) } }
        PendingTrackStore.checkpoint(context)
        Assert.assertEquals(finished, PendingTrackStore.load(context))

        PendingTrackStore.clear(context)
        RouteRecorder.closing = false
        during { RouteRecorder.discard() }
        PendingTrackStore.checkpoint(context)
        Assert.assertNull(PendingTrackStore.load(context))
    }
}
