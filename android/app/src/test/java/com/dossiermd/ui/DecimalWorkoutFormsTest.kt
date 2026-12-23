package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.width
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import com.google.gson.Gson
import com.dossiermd.ui.theme.ThemeMode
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
class DecimalWorkoutFormsTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    private var previousSystem = "metric"
    private lateinit var vault: OfflineVault
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val context get() = org.robolectric.RuntimeEnvironment.getApplication()
    @Before fun setup() {
        previousSystem = UnitSystemPrefs.system; UnitSystemPrefs.set("metric")
        runBlocking { WorkoutDraftStore.clear(context) }
        OfflineState.markOffline(1L)
        api = FakeApi()
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        vault = OfflineVault(tmp.root) { key }
        vault.setActiveScope("user-1", FAMILY_ID)
        repo = api.repository(vault)
        runBlocking { repo.tokens.save(TokenPair("access", "duration-entry-user-1")) }
    }
    @After fun cleanup() {
        vault.wipeAll(); api.stop(); OfflineState.markOnline(); UnitSystemPrefs.set(previousSystem)
        runBlocking { repo.tokens.clear(); WorkoutDraftStore.clear(context) }
    }

    // DECIMAL_FORM_CASE D26.sessionDuration
    // DECIMAL_FORM_CASE D26.setDuration

    @Test fun sessionDurationBlocksOversizedOnline() = duration(false, false)
    @Test fun setDurationBlocksOversizedOnline() = duration(true, false)
    @Test fun sessionDurationBlocksOversizedOffline() = duration(false, true)
    @Test fun setDurationBlocksOversizedOffline() = duration(true, true)
    private fun duration(set: Boolean, offline: Boolean) {
        if (!offline) OfflineState.markOnline()
        api.onMethod("families/$FAMILY_ID/workout-sessions", "POST", """{"id":"w","member_id":"mem-1","performed_on":"2026-10-01","activity_type":"running","exercises":[]}""")
        var saved = 0
        val draft = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-10-01", activity = "running", durationInput = "1",
            exercises = listOf(WorkoutDraftExercise(name = "Synthetic run", measurementType = "distance_duration",
                sets = listOf(WorkoutDraftSet(distanceKm = "1", duration = "1")))), submissionKey = "decimal-duration-capture")
        compose.renderScreen {
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(), initialDraft = draft,
                onDismiss = {}, onSaved = { saved++ })
        }
        val label = if (set) "mm:ss" else "Duration (mm:ss or minutes, optional)"
        val field = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
        if (hasAnyAncestor(hasScrollAction()).matches(field.fetchSemanticsNode())) field.performScrollTo()
        field.performTextReplacement("6,2")
        for (raw in listOf("35791394.2", "35791394,2", "2147483647:00", "596523:14:08", "9223372036854775807:00", "0:9223372036854775807", "9".repeat(308) + ".5", "9".repeat(308) + ",5", "9".repeat(308) + ":00")) {
            field.performTextReplacement(raw)
            field.assertTextContains(raw)
            field.assert(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.Error))
            compose.onNodeWithText("Log", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
            Assert.assertEquals(0, saved)
            Assert.assertTrue(runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty())
            Assert.assertTrue(api.requests.none { it.startsWith("POST") })
        }
        field.performTextReplacement("2:29")
        compose.onNodeWithText("Log", substring = false).performClick()
        if (!offline) compose.onNodeWithText("Done", substring = false).performClick()
        compose.waitUntil(10_000) { saved == 1 }
        val json = if (offline) runBlocking { repo.offlineQueue()!!.snapshot() }.single().bodyJson
            else api.requestBodies.single { it.first == "POST" }.third
        val body = Gson().fromJson(json, WorkoutSessionCreate::class.java)
        if (set) Assert.assertEquals(149, body.exercises.single().sets.single().duration_seconds)
        else Assert.assertEquals(149.0 / 60.0, body.duration_min!!, 0.0)
        if (offline) Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }
    // DECIMAL_FORM_CASE D25.weight
    // DECIMAL_FORM_CASE D25.distance
    // DECIMAL_FORM_CASE D25.rpe
    @Test fun commaAndDotReachTheRealSaveAfterMalformedNonblankBlocksTheRealSave() = decimalSets(false)
    @Test fun imperialLiveDraftKeepsRawTextConversionsAndPlateReadback() = decimalSets(true)
    @Test fun decimalSetsDotReachTheRealSave() = decimalSets(false, "6.2", 6.2)
    @Test fun decimalSetsOuterWhitespaceReachTheRealSave() = decimalSets(false, " 6,2 ", 6.2)
    @Test fun decimalSetsLeadingCommaReachTheRealSave() = decimalSets(false, ",5", 0.5)
    @Test fun decimalSetsLeadingDotReachTheRealSave() = decimalSets(false, ".5", 0.5)
    @Test fun decimalSetsTrailingCommaReachTheRealSave() = decimalSets(false, "6,", 6.0)
    @Test fun decimalSetsTrailingDotReachTheRealSave() = decimalSets(false, "6.", 6.0)
    @Test fun decimalSetsSingleSeparatorReachTheRealSave() = decimalSets(false, "1,234", 1.234)
    @Test fun tinyCommaDistanceRetainsRawTextThroughSiblingEdits() = decimalSets(false, "0,0021", 0.0021)
    private fun decimalSets(live: Boolean, raw: String = "6,2", expected: Double = 6.2) {
        UnitSystemPrefs.set(if (live) "imperial" else "metric")
        var saved = 0
        val draft = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-10-01", live = live, startedAtMs = System.currentTimeMillis() - 60_000, exercises = listOf(
            WorkoutDraftExercise(name = "Synthetic lift", sets = listOf(WorkoutDraftSet(completed = true, weight = "0.0000001", reps = "6", rpe = "2", rir = "2"))),
            WorkoutDraftExercise(name = "Synthetic run", measurementType = "distance_duration", sets = listOf(WorkoutDraftSet(completed = true, distanceKm = "0.0000001", duration = "2:29")))), submissionKey = "decimal-fields-capture")
        compose.renderScreen { WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(), initialDraft = draft, live = live,
            onDismiss = {}, onSaved = { saved++ }) }
        compose.onAllNodesWithContentDescription("More options for set 1").onFirst().performScrollTo().performClick()
        for (label in listOf(if (live) "lb" else "kg", "km", "RPE")) {
            val field = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
            field.performScrollTo().performTextReplacement("1e3")
            field.assertTextContains("1e3")
            compose.onNodeWithText(if (live) "Finish" else "Log", substring = false).assertIsNotEnabled()
            Assert.assertTrue(runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty())
            field.performTextReplacement(raw)
            field.assertTextContains(raw)
        }
        compose.onNode(hasSetTextAction() and hasText("km", substring = false)).assertTextContains(raw)
        compose.onNodeWithText(if (live) "Finish" else "Log", substring = false).performClick(); compose.waitUntil(10_000) { saved == 1 }
        val body = Gson().fromJson(runBlocking { repo.offlineQueue()!!.snapshot() }.single().bodyJson, WorkoutSessionCreate::class.java)
        Assert.assertEquals(if (live) Math.round(expected * 0.45359237 * 1000) / 1000.0 else expected, body.exercises[0].sets[0].weight!!, 0.0)
        Assert.assertEquals(expected, body.exercises[0].sets[0].rpe!!, 0.0)
        Assert.assertEquals(expected * 1000, body.exercises[1].sets[0].distance_m!!, 0.0)
        Assert.assertEquals(6, body.exercises[0].sets[0].reps)
    }

    @Test fun decimalSetDarkLarge() {
        val draft = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-10-01", exercises = listOf(
            WorkoutDraftExercise(name = "Synthetic lift", sets = listOf(WorkoutDraftSet(weight = "6,2", reps = "6", rpe = "1e3")))))
        compose.renderScreen(theme = ThemeMode.DARK, widthDp = 412, heightDp = 900, fontScale = 2f) {
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(), initialDraft = draft,
                onDismiss = {}, onSaved = {})
        }
        val more = compose.onNodeWithContentDescription("More options for set 1")
        if (hasAnyAncestor(hasScrollAction()).matches(more.fetchSemanticsNode())) more.performScrollTo()
        more.performClick()
        val rpe = compose.onNode(hasSetTextAction() and hasText("RPE", substring = false))
        if (hasAnyAncestor(hasScrollAction()).matches(rpe.fetchSemanticsNode())) rpe.performScrollTo()
        rpe.assertTextContains("1e3")
        rpe.assert(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.Error))
        compose.onNode(hasSetTextAction() and hasText("kg", substring = false)).assertTextContains("6,2")
        compose.onAllNodesWithText(DECIMAL_HINT).assertCountEquals(1)
        compose.onNodeWithText(DECIMAL_HINT).assert(SemanticsMatcher.keyIsDefined(
            androidx.compose.ui.semantics.SemanticsProperties.HideFromAccessibility))
        val hint = compose.onNodeWithText(DECIMAL_HINT).getUnclippedBoundsInRoot()
        val weight = compose.onNode(hasSetTextAction() and hasText("kg", substring = false)).getUnclippedBoundsInRoot()
        Assert.assertTrue("The shared hint spans the set row", hint.width > weight.width * 2)
        Assert.assertTrue("The shared hint is below the inputs", hint.top >= weight.bottom)
        compose.onNode(hasSetTextAction() and hasText("kg", substring = false)).assert(
            SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, DECIMAL_HINT))
        rpe.assert(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, DECIMAL_HINT))
        compose.onNodeWithText("Log", substring = false).assertIsNotEnabled()
        compose.capture("decimal-workout-set-dark-large")
        Assert.assertTrue(runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty())
    }

    @Test fun saveAsRoutineRefusesInvalidFields() = routineGate(false)
    @Test fun updateStartedRoutineRefusesInvalidFields() = routineGate(true)
    private fun routineGate(replace: Boolean) {
        OfflineState.markOnline()
        val path = "families/$FAMILY_ID/workout-routines"
        api.onMethod(path, "POST", """{"id":"new","name":"Routine","exercises":[]}""")
            .onMethod("$path/old", "DELETE", "{}", 204)
        val routine = Gson().fromJson("""{"id":"old","name":"Routine","exercises":[]}""", RoutineOut::class.java)
        val draft = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-10-01", title = "Routine", exercises = listOf(
            WorkoutDraftExercise(name = "Synthetic lift", sets = listOf(WorkoutDraftSet(weight = "20", reps = "6"))),
            WorkoutDraftExercise(name = "Synthetic run", measurementType = "distance_duration", sets = listOf(WorkoutDraftSet(distanceKm = "1", duration = "1")))))
        compose.renderScreen { WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(), initialDraft = draft,
            startedFromRoutine = if (replace) routine else null, onDismiss = {}, onSaved = {}) }
        val action = if (replace) "Update routine “Routine”" else "Save as routine"
        for ((label, bad, correction) in listOf(Triple("kg", "1e3", "6,2"), Triple("mm:ss", "2147483647:00", "2:29"))) {
            val input = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
            input.performScrollTo().performTextReplacement(bad)
            compose.onNodeWithText(action, substring = false).performScrollTo().assertIsNotEnabled().tapEvenIfDisabled()
            Assert.assertTrue(api.requests.none { it.startsWith("POST") || it.startsWith("DELETE") })
            input.performScrollTo().performTextReplacement(correction)
        }
        compose.onNodeWithText(action, substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) { api.requestBodies.any { it.first == "POST" && it.second == path } }
        val body = Gson().fromJson(api.requestBodies.single { it.first == "POST" }.third, RoutineCreate::class.java)
        Assert.assertEquals(6.2, body.exercises[0].sets[0].weight!!, 0.0)
        Assert.assertEquals(149, body.exercises[1].sets[0].duration_seconds)
    }
}
