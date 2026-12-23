package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class OfflineWorkoutEntryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        runBlocking { WorkoutDraftStore.clear(org.robolectric.RuntimeEnvironment.getApplication()) }
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya"}]""")
        api.on("$base/workout-sessions", "{}", 503)
        OfflineState.markOffline(1L)
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline(); ActivePerson.memberId = null; PendingAdd.target = null }

    @Test fun shellAllowsCreateWithoutExactWorkoutHistory() {
        Assert.assertTrue(offlineRouteAvailable("exercise/{memberId}"))
        Assert.assertTrue(offlineRouteAvailable(Dest.Exercise.route))
    }

    @Test fun offlineEntryUsesCanonicalLocalExerciseEditorWithoutCatalogWrites() {
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession()) }
        compose.awaitText("Workout history and analytics need a connection.")
        compose.onNodeWithText("Log workout", substring = false).performClick()
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Search exercises to add").performScrollTo().performTextInput("Offline squat")
        compose.onNodeWithText("Add \"Offline squat\" as custom").performScrollTo().performClick()
        compose.awaitText("Add “Offline squat”")
        compose.onNode(isToggleable() and hasAnyAncestor(isDialog())).assertIsOff().assertIsNotEnabled()
        compose.onNodeWithText("Add", substring = false).performClick()
        // The exercise-name SectionCard title is announced in its natural case now (Common.kt
        // SectionLabel a11y fix: `.uppercase()` is visual-only; semantics carry the original
        // string) — "Offline squat" as typed, not "OFFLINE SQUAT".
        compose.onNodeWithText("Offline squat", substring = false).assertExists()
        Assert.assertFalse(api.requests.any { it.contains("exercise-catalog") })
        Assert.assertFalse(api.requests.any { it.contains("workout-sessions") })
    }
}
