package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.SemanticsActions
import com.dossiermd.data.*
import com.dossiermd.data.offline.*
import com.google.gson.Gson
import java.io.File
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class WorkoutCaptureWorkflowTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private val path = "families/$FAMILY_ID/workout-sessions"
    private val context get() = org.robolectric.RuntimeEnvironment.getApplication()
    private val draft = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-09-17", title = "Evening strength",
        exercises = listOf(WorkoutDraftExercise(name = "Squat", sets = listOf(WorkoutDraftSet(completed = true, weight = "40", reps = "8")))),
        submissionKey = "capture-stable-key-0001")
    @Before fun setup() {
        runBlocking { WorkoutDraftStore.clear(context) }
        OfflineState.markOffline(1L)
        api = FakeApi().onMethod(path, "POST", """{"id":"workout-1","idempotent_replay":true}""", 201)
        vault = OfflineVault(tmp.root) { key }; vault.setActiveScope("user-1", FAMILY_ID)
        repo = api.repository(vault)
        // Offline unlock may have only a refresh token; capture must still be authenticated.
        runBlocking { NativeRefreshFixtures.saveRefreshOnly(repo.tokens, TokenPair("fixture-access", "refresh-workout-user-1")) }
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline(); runBlocking { repo.tokens.clear(); WorkoutDraftStore.clear(context) } }
    private fun render(draft: WorkoutDraftData = this.draft, onSaved: () -> Unit = {}) {
        compose.renderScreen { WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(), live = draft.live, initialDraft = draft, onDismiss = {}, onSaved = onSaved) }
        compose.awaitText(if (draft.live) "Workout in progress" else "Log a workout")
    }
    @Test fun doubleTapCapturesOneWorkoutWithOriginalDateAndSetsAndClearsDraft() {
        var saved = 0
        render { saved++ }
        val action = compose.onNodeWithText("Log", substring = false).fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        compose.runOnIdle { action(); action() }
        compose.waitUntil(10_000) { saved == 1 }
        runBlocking {
            val captured = OfflineQueue(tmp.root, { key }, "user-1").snapshot().single()
            Assert.assertEquals("capture-stable-key-0001", captured.idempotencyKey)
            val body = Gson().fromJson(captured.bodyJson, WorkoutSessionCreate::class.java)
            Assert.assertEquals("2026-09-17", body.performed_on)
            Assert.assertEquals("mem-1", body.member_id)
            Assert.assertEquals(8, body.exercises.single().sets.single().reps)
            Assert.assertEquals(40.0, body.exercises.single().sets.single().weight!!, 0.0)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }
    @Test fun diskFailureKeepsDraftAndDoesNotClaimSaved() {
        File(tmp.root, "user-1/queue.bin.tmp").mkdirs()
        var saved = 0; render { saved++ }
        compose.onNodeWithText("Log", substring = false).performClick()
        // Nothing was sent: the typed storage failure says so, and never "we couldn't confirm".
        compose.awaitText("Could not save on this device. Your details are still here.")
        Assert.assertEquals(0, compose.countOf(KEYED_WRITE_UNKNOWN))
        Assert.assertEquals(0, saved)
        runBlocking {
            Assert.assertTrue(repo.offlineQueue()!!.snapshot().isEmpty())
            Assert.assertEquals("capture-stable-key-0001", WorkoutDraftStore.load(context)?.submissionKey)
        }
    }
    @Test fun aWorkoutCorrectedAfterADiskFailureIsSavedAsCorrected() {
        val blocker = File(tmp.root, "user-1/queue.bin.tmp").apply { mkdirs() }
        var saved = 0; render { saved++ }
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.awaitText("Could not save on this device. Your details are still here.")
        blocker.deleteRecursively()
        compose.onNodeWithText("Evening strength").performTextReplacement("Corrected strength")
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.waitUntil(10_000) { saved == 1 }
        runBlocking {
            val captured = OfflineQueue(tmp.root, { key }, "user-1").snapshot().single()
            Assert.assertEquals("capture-stable-key-0001", captured.idempotencyKey)
            Assert.assertEquals("Corrected strength", Gson().fromJson(captured.bodyJson, WorkoutSessionCreate::class.java).title)
        }
    }
    @Test fun aLiveWorkoutSavedAgainAfterADiskFailureKeepsWhenItWasFinished() {
        val blocker = File(tmp.root, "user-1/queue.bin.tmp").apply { mkdirs() }
        var saved = 0
        render(draft.copy(live = true, startedAtMs = System.currentTimeMillis() - 3_600_000)) { saved++ }
        compose.onNodeWithText("Finish", substring = false).performClick()
        compose.awaitText("Could not save on this device. Your details are still here.")
        val finished = finishedEnd()
        blocker.deleteRecursively()
        Thread.sleep(50)
        compose.onNodeWithText("Finish", substring = false).performClick()
        compose.waitUntil(10_000) { saved == 1 }
        Assert.assertEquals(finished, endedAt(queued().single().bodyJson))
    }
    private fun endedAt(body: String) = Gson().fromJson(body, WorkoutSessionCreate::class.java).ended_at
    private fun finishedEnd() = java.time.Instant.ofEpochMilli(runBlocking { WorkoutDraftStore.load(context) }!!.finishedAtMs!!).toString()
    private fun queued() = runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() }
    /** The Exercise screen's part: "Resume later" closes the editor, and the draft opens it again. */
    private fun renderReopenable(draft: WorkoutDraftData, onSaved: () -> Unit): () -> Unit {
        var shown by mutableStateOf<WorkoutDraftData?>(draft)
        compose.renderScreen {
            shown?.let { WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", it.day, null, emptyList(), live = it.live, initialDraft = it,
                onDismiss = { shown = null }, onSaved = onSaved) }
        }
        compose.awaitText(if (draft.live) "Workout in progress" else "Log a workout")
        return {
            compose.onNodeWithContentDescription("Close the workout editor").performClick()
            compose.awaitText("Resume later")
            compose.onNodeWithText("Resume later").performClick()
            compose.waitUntil(10_000) { shown == null }
            compose.runOnIdle { shown = runBlocking { WorkoutDraftStore.load(context) } }
            compose.awaitText(if (draft.live) "Workout in progress" else "Log a workout")
        }
    }
    @Test fun aCorrectionAfterADiskFailureSurvivesResumeLater() {
        val blocker = File(tmp.root, "user-1/queue.bin.tmp").apply { mkdirs() }
        var saved = 0
        val reopen = renderReopenable(draft.copy(live = true, startedAtMs = System.currentTimeMillis() - 3_600_000)) { saved++ }
        compose.onNodeWithText("Finish", substring = false).performClick()
        compose.awaitText("Could not save on this device. Your details are still here.")
        val finished = finishedEnd()
        blocker.deleteRecursively()
        compose.onNodeWithText("Evening strength").performTextReplacement("Corrected strength")
        reopen()
        Assert.assertEquals(0, compose.countOf("Retry captured workout"))
        compose.awaitText("Corrected strength")
        Thread.sleep(50)
        compose.onNodeWithText("Finish", substring = false).performClick()
        compose.waitUntil(10_000) { saved == 1 }
        val captured = queued().single()
        Assert.assertEquals("capture-stable-key-0001", captured.idempotencyKey)
        Assert.assertEquals("Corrected strength", Gson().fromJson(captured.bodyJson, WorkoutSessionCreate::class.java).title)
        Assert.assertEquals(finished, endedAt(captured.bodyJson))
    }
    @Test fun aCorrectionAfterADiskFailureIsKeptInTheDraftAsItIsTyped() {
        File(tmp.root, "user-1/queue.bin.tmp").mkdirs()
        render()
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.awaitText("Could not save on this device. Your details are still here.")
        compose.onNodeWithText("Evening strength").performTextReplacement("Corrected strength")
        compose.waitUntil(10_000) { runBlocking { WorkoutDraftStore.load(context) }?.title == "Corrected strength" }
        Assert.assertNull(runBlocking { WorkoutDraftStore.load(context) }?.submissionBody)
    }
    @Test fun aCorrectedWorkoutIsHeldInTheDraftWhileItIsSent() {
        OfflineState.markOnline(); api.onMethod(path, "POST", "{}", 422)
        var saved = 0; render { saved++ }
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.awaitText("Done")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.awaitText("Workout was not accepted (422). Your draft is still here.")
        compose.onNodeWithText("Evening strength").performTextReplacement("Corrected strength")
        // A lost answer or a crash from here on must replay these bytes, never mint others.
        var sent: String? = null
        var held: String? = null
        api.onMethodResponse(path, "POST") { request ->
            sent = request.body.readUtf8()
            held = runBlocking { WorkoutDraftStore.load(context) }?.submissionBody
            okhttp3.mockwebserver.MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json")
                .setBody("""{"id":"workout-1"}""")
        }
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.waitUntil(10_000) { saved == 1 }
        Assert.assertTrue(sent!!.contains("Corrected strength"))
        Assert.assertEquals(sent, held)
    }
    @Test fun aLiveWorkoutCorrectedAfterARefusalKeepsWhenItWasFinished() {
        OfflineState.markOnline(); api.onMethod(path, "POST", "{}", 422)
        var saved = 0
        val reopen = renderReopenable(draft.copy(live = true, startedAtMs = System.currentTimeMillis() - 3_600_000)) { saved++ }
        compose.onNodeWithText("Finish", substring = false).performClick()
        compose.awaitText("Done")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.awaitText("Workout was not accepted (422). Your draft is still here.")
        val finished = finishedEnd()
        compose.onNodeWithText("Evening strength").performTextReplacement("Corrected strength")
        reopen()
        OfflineState.markOffline(1L)
        Thread.sleep(50)
        compose.onNodeWithText("Finish", substring = false).performClick()
        compose.waitUntil(10_000) { saved == 1 }
        val captured = queued().single()
        Assert.assertEquals("Corrected strength", Gson().fromJson(captured.bodyJson, WorkoutSessionCreate::class.java).title)
        Assert.assertEquals(finished, endedAt(captured.bodyJson))
    }
    @Test fun rejectedInitialPostRetainsEditableDraftAndDoesNotQueue() {
        OfflineState.markOnline(); api.onMethod(path, "POST", "{}", 422)
        var saved = 0; render { saved++ }
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.awaitText("Done")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.awaitText("Workout was not accepted (422). Your draft is still here.")
        Assert.assertEquals(0, saved)
        Assert.assertEquals(listOf(path to "capture-stable-key-0001"), api.requestIdempotencyKeys.toList())
        runBlocking { Assert.assertTrue(repo.offlineQueue()!!.snapshot().isEmpty()); Assert.assertNull(WorkoutDraftStore.load(context)?.submissionBody) }
    }
    @Test fun idOnlyOnlineReceiptCompletesCapture() {
        OfflineState.markOnline()
        var saved = 0; render { saved++ }
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.awaitText("Done"); compose.onNodeWithText("Done", substring = false).performClick()
        compose.waitUntil(10_000) { saved == 1 }
        Assert.assertEquals(listOf(path to "capture-stable-key-0001"), api.requestIdempotencyKeys.toList())
        runBlocking { Assert.assertTrue(repo.offlineQueue()!!.snapshot().isEmpty()) }
    }

    @Test fun ageParkedWorkoutHasHistoryReviewAndNoRetrySync() {
        val body = WorkoutSessionCreate("mem-1", "2026-09-17", title = "Parked workout", exercises = emptyList())
        val captured = OfflineQueue.PendingWrite("parked-workout-key", "workout", FAMILY_ID, "workout-sessions", Gson().toJson(body), 1234)
        runBlocking {
            val queue = repo.offlineQueue()!!
            queue.enqueue(captured); queue.prepareForSend(captured.idempotencyKey, queue.retryClock.wallMs())
        }
        compose.renderScreen { ScreenColumn("Pending") { PendingWorkouts(repo, FAMILY_ID, "mem-1", true) } }
        compose.awaitText("Saved on this device · check your saved history")
        compose.onNodeWithText("Retry sync").assertDoesNotExist()
        compose.onNodeWithText("Saved on this device · awaiting sync").assertDoesNotExist()
        compose.onNodeWithText("Discard").performClick()
        compose.awaitText("This removes the copy on this device. It may already be in your saved history.")
        compose.onNodeWithText("Keep").performClick()
        runBlocking { Assert.assertEquals("expired", repo.offlineQueue()!!.snapshot().single().retryBlockedReason) }
    }

    @Test fun failedReceiptIsReviewableWithoutNotificationsAndScopedToCurrentPerson() {
        val body = WorkoutSessionCreate("mem-1", "2026-09-17", title = "Saved strength",
            exercises = listOf(WorkoutExerciseDto(name = "Squat", sets = listOf(WorkoutSetDto(reps = 8, weight = 40.0)))))
        val captured = OfflineQueue.PendingWrite("failed-workout-key", "workout", FAMILY_ID, "workout-sessions", Gson().toJson(body), 1234)
        runBlocking {
            val queue = repo.offlineQueue()!!
            queue.enqueue(captured); applyReplayResponse(queue, captured, 403)
            queue.enqueue(captured.copy(idempotencyKey = "other-person-key", bodyJson = Gson().toJson(body.copy(member_id = "mem-2", title = "Private other person"))))
            queue.enqueue(captured.copy(idempotencyKey = "other-family-key", familyId = "other-family", bodyJson = Gson().toJson(body.copy(title = "Private other family"))))
            vault.queue("other-account").enqueue(captured.copy(bodyJson = Gson().toJson(body.copy(title = "Private other account"))))
        }
        compose.renderScreen { ScreenColumn("Pending") { PendingWorkouts(repo, FAMILY_ID, "mem-1", true) } }
        compose.awaitText("Could not sync (403) · saved on this device")
        compose.onNodeWithText("Private other person").assertDoesNotExist()
        compose.onNodeWithText("Private other family").assertDoesNotExist()
        compose.onNodeWithText("Private other account").assertDoesNotExist()
        compose.onNodeWithText("Review saved workout").performClick()
        compose.onNodeWithText("8 reps · 40.0 kg").assertExists()
        compose.onNodeWithText("Discard", substring = false).performClick()
        compose.awaitText("Discard saved workout?")
        compose.onNode(hasText("Discard") and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Saved strength").fetchSemanticsNodes().isEmpty() }
        runBlocking { Assert.assertFalse(OfflineQueue(tmp.root, { key }, "user-1").snapshot().any { it.idempotencyKey == captured.idempotencyKey }) }
    }

    @Test fun restartAfterEnqueueUsesFrozenDraftBodyRatherThanMintingAnotherCapture() {
        val body = WorkoutSessionCreate("mem-1", draft.day, title = "Original capture", exercises = emptyList())
        val json = Gson().toJson(body)
        val captured = OfflineQueue.PendingWrite(draft.submissionKey!!, "workout", FAMILY_ID, "workout-sessions", json, 1234)
        runBlocking { repo.offlineQueue()!!.enqueue(captured) }
        var saved = 0
        compose.renderScreen { WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(),
            initialDraft = draft.copy(submissionBody = json), onDismiss = {}, onSaved = { saved++ }) }
        compose.awaitText("Retry captured workout")
        compose.onNodeWithText("Retry save", substring = false).performClick()
        compose.waitUntil(10_000) { saved == 1 }
        runBlocking {
            val rows = OfflineQueue(tmp.root, { key }, "user-1").snapshot()
            Assert.assertEquals(listOf(captured), rows)
        }
    }

    @Test fun delayedAcknowledgementCannotClearAnotherCaptureDraft() = runBlocking {
        WorkoutDraftStore.save(context, WorkoutDraftStore.toJson(draft.copy(submissionKey = "new-account-capture")))
        WorkoutDraftStore.clearCapture(context, "capture-stable-key-0001")
        Assert.assertEquals("new-account-capture", WorkoutDraftStore.load(context)?.submissionKey)
        WorkoutDraftStore.clearCapture(context, "new-account-capture")
        Assert.assertNull(WorkoutDraftStore.load(context))
    }

    @Test fun unauthenticatedNilVaultCannotSubmitAWorkout() = runBlocking {
        val noVault = api.repository()
        noVault.tokens.clear()
        Assert.assertTrue(runCatching { noVault.logWorkout(FAMILY_ID, "{}", "unauthenticated-key") }.isFailure)
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }
}
