package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.runtime.mutableStateOf
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import com.google.gson.Gson
import com.dossiermd.ui.theme.DossierMDTheme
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
class WorkoutDurationEntryTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val context get() = org.robolectric.RuntimeEnvironment.getApplication()
    @Before fun setup() {
        runBlocking { WorkoutDraftStore.clear(context) }
        OfflineState.markOffline(1L)
        api = FakeApi()
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        val vault = OfflineVault(tmp.root) { key }
        vault.setActiveScope("user-1", FAMILY_ID)
        repo = api.repository(vault)
        runBlocking { NativeRefreshFixtures.saveRefreshOnly(repo.tokens, TokenPair("fixture-access", "duration-entry-user-1")) }
    }
    @After fun cleanup() {
        api.stop(); OfflineState.markOnline()
        runBlocking { repo.tokens.clear(); WorkoutDraftStore.clear(context) }
    }

    @Test fun durationOnlyWalkLogsImmediatelyToPendingWithOriginalDateAndDuration() {
        var saved = 0
        val draft = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-10-07", title = "Evening walk",
            activity = "walking", durationInput = "1", submissionKey = "duration-walking-key-0001")
        compose.renderScreen {
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(),
                initialDraft = draft, onDismiss = {}, onSaved = { saved++ })
        }
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Log", substring = false).assertIsEnabled().performClick()
        compose.waitUntil(10_000) { saved == 1 }
        runBlocking {
            val pending = repo.offlineQueue()!!.snapshot().single()
            val body = Gson().fromJson(pending.bodyJson, WorkoutSessionCreate::class.java)
            Assert.assertEquals("walking", body.activity_type)
            Assert.assertEquals("2026-10-07", body.performed_on)
            Assert.assertEquals(1.0, body.duration_min!!, 0.0)
            Assert.assertTrue(body.exercises.isEmpty())
            Assert.assertEquals("duration-walking-key-0001", pending.idempotencyKey)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    @Test fun strengthStillRequiresExerciseAndExplainsDisabledLog() {
        compose.renderScreen {
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", "2026-10-07", null, emptyList(),
                prefillActivity = "strength_training", onDismiss = {}, onSaved = {})
        }
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Log", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Add an exercise with at least one set.").assertIsDisplayed()
    }

    @Test fun durationEntryPreserves149SecondsAnd400MeterPaceInTheSavedBody() {
        var saved = false
        val draft = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-10-07", activity = "running",
            durationInput = "2:29", submissionKey = "duration-149-seconds-key")
        compose.renderScreen {
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(),
                initialDraft = draft, onDismiss = {}, onSaved = { saved = true })
        }
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Log", substring = false).assertIsEnabled().performClick()
        compose.waitUntil(10_000) { saved }
        val pending = runBlocking { repo.offlineQueue()!!.snapshot().single() }
        val body = Gson().fromJson(pending.bodyJson, WorkoutSessionCreate::class.java)
        Assert.assertEquals(149.0 / 60.0, body.duration_min!!, 0.0)
        val seconds = sessionDurationSecondsK(null, null, body.duration_min, 0)
        Assert.assertEquals(149.0, seconds, 0.0)
        Assert.assertEquals("6:13 /km", formatPaceW(400.0, seconds))
    }

    @Test fun durationOnlyDraftPersistsForResumeLaterAndConfigurationRestore() {
        val open = mutableStateOf(true)
        val resume = mutableStateOf<WorkoutDraftData?>(null)
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                if (open.value) WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", "2026-10-07", null, emptyList(),
                    prefillActivity = "walking", initialDraft = resume.value,
                    onDismiss = { open.value = false }, onSaved = { Assert.fail("No submit") })
            }
        }
        compose.onNodeWithText("Workout name").performTextInput("Walking draft")
        compose.onNodeWithText("Duration (mm:ss or minutes, optional)").performScrollTo().performTextInput("1")
        compose.waitUntil(5_000) { runBlocking { WorkoutDraftStore.load(context) }?.durationInput == "1" }
        val captured = runBlocking { WorkoutDraftStore.load(context) }!!
        Assert.assertEquals("walking", captured.activity)
        Assert.assertTrue(captured.exercises.isEmpty())
        compose.onNodeWithContentDescription("Close the workout editor").performClick()
        compose.onNodeWithText("Resume later", substring = false).performClick()
        compose.waitUntil(5_000) { !open.value }
        compose.runOnIdle { resume.value = captured; open.value = true }
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Walking draft").assertExists()
        compose.onNodeWithText("Duration (mm:ss or minutes, optional)").performScrollTo().assertTextContains("1")
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("Walking draft").assertExists()
        compose.onNodeWithText("Duration (mm:ss or minutes, optional)").performScrollTo().assertTextContains("1")
        Assert.assertEquals(captured.submissionKey, runBlocking { WorkoutDraftStore.load(context) }?.submissionKey)
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    @Test fun resumeLaterFlushesLatestDraftBeforeDebounceUnderThePinnedOwnerAndKey() {
        val original = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-10-07", title = "Earlier walk",
            activity = "walking", durationInput = "1", submissionKey = "resume-before-debounce-key",
            ownerUserId = "user-1")
        runBlocking { WorkoutDraftStore.save(context, WorkoutDraftStore.toJson(original)) }
        val open = mutableStateOf(true)
        val resumed = mutableStateOf(original)
        compose.renderScreen {
            if (open.value) WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", original.day, null, emptyList(),
                initialDraft = resumed.value, onDismiss = { open.value = false }, onSaved = { Assert.fail("No submit") })
        }
        compose.awaitText("Log a workout")
        // Freeze the composition clock so the 400 ms autosave is still pending at explicit close.
        compose.mainClock.autoAdvance = false
        compose.onNodeWithText("Workout name").performTextReplacement("Latest walk")
        compose.mainClock.advanceTimeByFrame()
        compose.onNodeWithText("Duration (mm:ss or minutes, optional)").performScrollTo().performTextReplacement("12:30")
        compose.mainClock.advanceTimeByFrame()
        compose.onNodeWithContentDescription("Close the workout editor").performClick()
        compose.mainClock.advanceTimeByFrame()
        compose.onNodeWithText("Resume later", substring = false).performClick()
        compose.mainClock.advanceTimeByFrame()
        // The save answers on another thread; run what it queues without moving the frozen clock.
        compose.waitUntil(5_000) { compose.mainClock.scheduler.runCurrent(); !open.value }
        val latest = runBlocking { WorkoutDraftStore.load(context) }!!
        Assert.assertEquals("Latest walk", latest.title)
        Assert.assertEquals("12:30", latest.durationInput)
        Assert.assertEquals(original.submissionKey, latest.submissionKey)
        Assert.assertEquals("user-1", latest.ownerUserId)
        Assert.assertEquals(FAMILY_ID, latest.familyId)
        Assert.assertEquals("mem-1", latest.memberId)
        compose.mainClock.autoAdvance = true
        compose.runOnIdle { resumed.value = latest; open.value = true }
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Workout name").assertTextContains("Latest walk")
        compose.onNodeWithText("Duration (mm:ss or minutes, optional)").performScrollTo().assertTextContains("12:30")
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    @Test fun resumeLaterKeepsEditorOpenWhenThePinnedOwnerCanNoLongerPersist() {
        val original = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-10-07", title = "Unsent walk",
            activity = "walking", durationInput = "1", submissionKey = "resume-owner-fence-key", ownerUserId = "user-1")
        var dismissed = false
        compose.renderScreen {
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", original.day, null, emptyList(),
                initialDraft = original, onDismiss = { dismissed = true }, onSaved = {})
        }
        compose.awaitText("Log a workout")
        // Autosave establishes the production capture pin before changing session ownership.
        compose.waitUntil(5_000) { runBlocking { WorkoutDraftStore.load(context) }?.submissionKey == original.submissionKey }
        runBlocking { repo.tokens.clear() }
        compose.onNodeWithContentDescription("Close the workout editor").performClick()
        compose.onNodeWithText("Resume later", substring = false).performClick()
        compose.awaitText("Could not save your draft on this device. Keep this editor open and retry.")
        Assert.assertFalse(dismissed)
        compose.onNodeWithText("Workout name").assertTextContains("Unsent walk")
        Assert.assertNull(runBlocking { WorkoutDraftStore.load(context) })
    }


    @Test fun strictDecimalAndOverflowDurationTwins() {
        for ((raw, seconds) in listOf("6,2" to 372, "6.2" to 372, "2:29" to 149, "1:02:10" to 3730,
            "35791394:07" to Int.MAX_VALUE, "596523:14:07" to Int.MAX_VALUE)) Assert.assertEquals(seconds, parseDurationToSecondsW(raw))
        for (raw in listOf("1e3", "1,234,5", "1 234", "Infinity", "35791394.2", "35791394,2", "2147483647:00", "596523:14:08", "9223372036854775807:00", "0:9223372036854775807", "9".repeat(308) + ".5", "9".repeat(308) + ",5", "9".repeat(308) + ":00")) {
            Assert.assertNull(raw, parseDurationToSecondsW(raw))
            Assert.assertEquals(raw, filterDurationInput(raw))
        }
    }

    @Test fun aLiveWorkoutLeftOvernightAsksForItsRealLengthEvenOffline() {
        var saved = false
        val startedAt = System.currentTimeMillis() - 23 * 3600_000L
        val draft = WorkoutDraftData(FAMILY_ID, "mem-1", java.time.LocalDate.now().toString(), live = true, startedAtMs = startedAt,
            activity = "yoga", submissionKey = "overnight-live-key-0001")
        compose.renderScreen {
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(), live = true,
                initialDraft = draft, historyAvailable = false, onDismiss = {}, onSaved = { saved = true })
        }
        compose.awaitText("Workout in progress")
        compose.onNodeWithText("Finish", substring = false).assertIsEnabled().performClick()
        compose.awaitText("The clock ran for 23h 0m. How long was the workout?")
        compose.onNodeWithText("Done").assertIsNotEnabled()
        compose.onNodeWithText("Workout length (h:mm or minutes)").performTextInput("1500")
        compose.onNodeWithText(REAL_LENGTH_ERROR).assertExists()
        compose.onNodeWithText("Done").assertIsNotEnabled()
        compose.onNodeWithText("Workout length (h:mm or minutes)").performTextReplacement("40")
        // No history was loaded, so the week's total is unknown.
        compose.onNodeWithText("of 150 min", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Done").assertIsEnabled().performClick()
        compose.waitUntil(10_000) { saved }
        val pending = runBlocking { repo.offlineQueue()!!.snapshot().single() }
        val body = Gson().fromJson(pending.bodyJson, WorkoutSessionCreate::class.java)
        Assert.assertEquals(2400.0, sessionDurationSecondsK(body.started_at, body.ended_at, null, 0), 0.0)
    }
}
