package com.dossiermd.ui

import android.app.Activity
import android.content.Intent
import android.net.Uri
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.core.app.ActivityOptionsCompat
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.github.takahirom.roborazzi.captureRoboImage
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ExerciseReplacementImportRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    @Before fun setup() {
        // These fixtures start without a resumable workout; editor tests persist drafts.
        kotlinx.coroutines.runBlocking {
            val context = org.robolectric.RuntimeEnvironment.getApplication()
            WorkoutDraftStore.clear(context)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya"}]""")
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    @Test fun replacementCleanupRetryNeverCreatesSecondReplacement() {
        val routine = RoutineOut("old-1", "Strength A", member_id = "mem-1",
            exercises = listOf(RoutineExerciseDto(name = "Squat", sets = listOf(RoutineSetDto(weight = 50.0, reps = 8)))))
        // The routine list resolves independently of the disclosure buttons.
        // Keep it deliberately later so this regression cannot rely on HTTP completion order.
        api.on("$base/workout-routines", gson.toJson(listOf(routine)), bodyDelayMs = 500)
        api.onMethod("$base/workout-routines", "POST", gson.toJson(routine.copy(id = "new-1")))
        api.onMethod("$base/workout-routines/old-1", "DELETE", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession()) }
        compose.awaitText("Workouts, goals & details")
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.settleFakeApi()
        compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        compose.awaitText("Strength A")
        compose.onNodeWithText("Edit", substring = false).performScrollTo().assertIsDisplayed().performClick()
        compose.awaitText("Edit routine")
        compose.onNodeWithText("Workout name").performTextReplacement("Strength B")
        compose.onNodeWithText("Update routine", substring = false).performClick()
        compose.awaitText("Replacement saved; original remains")
        compose.onNode(isDialog() and hasAnyDescendant(hasText("Replacement saved; original remains")))
            .captureRoboImage("src/test/snapshots/exercise-replacement-cleanup-error.png", SCREENSHOT_OPTIONS)
        Assert.assertEquals(1, api.requests.count { it == "POST $base/workout-routines" })
        api.onMethod("$base/workout-routines/old-1", "DELETE", "{}", 200, 1200)
        compose.onNodeWithText("Retry cleanup").performClick()
        compose.awaitText("Removing original…")
        compose.onNodeWithText("Removing original…").assertIsNotEnabled()
        compose.onNodeWithText("Keep both routines").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Edit routine").fetchSemanticsNodes().isEmpty() }
        // Retry cleanup replays the keyed create (the server answers with the same copy): two sends,
        // ONE key, so a lost answer can never make a second replacement.
        api.assertOneCreateKey("$base/workout-routines", sends = 2)
        Assert.assertEquals(2, api.requests.count { it == "DELETE $base/workout-routines/old-1" })
        Assert.assertFalse(api.requests.any { it == "DELETE $base/workout-routines/new-1" })
    }
    @Test fun routeImportRetryRetainsSelectedFileAndOriginalBytes() {
        val directory = java.nio.file.Files.createTempDirectory("exercise-route-import").toFile()
        val file = File(directory, "evening-route.gpx")
        file.writeText("<gpx><trk><name>Original route</name></trk></gpx>")
        val registry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I, options: ActivityOptionsCompat?) {
                dispatchResult(requestCode, Activity.RESULT_OK, Intent().setData(Uri.fromFile(file)))
            }
        }
        val owner = object : ActivityResultRegistryOwner { override val activityResultRegistry = registry }
        val path = "$base/workout-sessions/import"
        api.onMethod(path, "POST", "{}", 503)
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides owner) {
                ExerciseScreen(repo, testSession(), view = "cardio", todayDate = java.time.LocalDate.parse("2026-09-08"))
            }
        }
        // The action row appears after history and goal settle; the disclosure also exists
        // in the loading skeleton and no longer contains route import.
        compose.awaitText("Import route")
        compose.onNodeWithText("Import route").performScrollTo().assertIsEnabled().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Selected route: ${file.name}").assertExists()
        compose.onNodeWithText("Retry").performScrollTo()
        compose.onAllNodesWithText("Resume", substring = false).assertCountEquals(0)
        compose.capture("exercise-route-import-retry-error")
        file.writeText("Changed after initial selection")
        api.onMethod(path, "POST", gson.toJson(WorkoutSessionOut("imported-1", "mem-1", "2026-09-08")), 200, 1200)
        compose.retryUnknownWrite()
        compose.awaitText("Importing route…")
        compose.onNodeWithText("Importing route…").assertIsNotEnabled()
        compose.onNodeWithText("Selected route: ${file.name}").assertExists()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Selected route: ${file.name}").fetchSemanticsNodes().isEmpty() }
        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == path }.map { it.third }
        Assert.assertEquals(2, bodies.size)
        bodies.forEach { body -> Assert.assertTrue(body.contains("Original route")); Assert.assertFalse(body.contains("Changed after initial selection")); Assert.assertTrue(body.contains("mem-1")) }
        directory.deleteRecursively()
    }
}
