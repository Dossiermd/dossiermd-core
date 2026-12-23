package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.design.SCREEN_HEADER_TAG
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

/**
 * Every write affordance on the Exercise hub is reachable WITHOUT opening a disclosure.
 *
 * The regression this pins: the whole action row — Start workout, Log, Import route — plus the
 * "Workout in progress" resume banner lived inside the collapsed "Workouts, goals & details"
 * link, so on Overview, Strength, Classes and Sport the only visible way to record a workout was
 * the bottom-bar "+" sheet, the LIVE session had no entry point at all, and a draft left behind by
 * a crash mid-workout was invisible until the user happened to open the link.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ExerciseActionsVisibleTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 6)
    private val gson = Gson()
    private val context get() = RuntimeEnvironment.getApplication()

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context) }
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","birth_year":1987}]""")
        api.on("$base/workout-sessions", gson.toJson(listOf(
            WorkoutSessionOut("strength", "mem-1", "2026-09-01", duration_min = 58.0,
                exercises = listOf(WorkoutExerciseDto(catalog_item_id = "squat", name = "Back squat",
                    sets = List(4) { WorkoutSetDto(weight = 82.5, reps = 5) }))),
            WorkoutSessionOut("run", "mem-1", "2026-09-02", activity_type = "running", title = "Morning run",
                started_at = "2026-09-02T08:00:00Z", ended_at = "2026-09-02T08:40:00Z", total_distance_m = 5000.0),
            WorkoutSessionOut("class", "mem-1", "2026-09-03", activity_type = "pilates",
                class_name = "Reformer pilates", studio = "Studio Nine", duration_min = 50.0),
            WorkoutSessionOut("sport", "mem-1", "2026-09-04", activity_type = "sport", title = "Tennis",
                notes = "Doubles", duration_min = 90.0),
        )))
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1", weekly_sessions_target = 4)))
        api.on("$base/exercise-catalog", gson.toJson(listOf(
            ExerciseCatalogItemOut("squat", "Back squat", primary_muscles = listOf("quadriceps")))))
        api.on("$base/events", """[]""")
        api.on("$base/measurements", "[]")
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context) }
    }

    private fun render(view: String, role: String = "owner") {
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(role = role), view = view, todayDate = day) }
        // Readiness is the history + goal reads landing, not the chrome: the skeleton draws the
        // disclosure too, so asserting on it alone would pass before anything had loaded.
        compose.awaitText("Workouts, goals & details")
        compose.waitUntil(20_000) { compose.countOf("Loading training history…") == 0 }
    }

    private fun liveDraft() = runBlocking {
        WorkoutDraftStore.save(context, WorkoutDraftStore.toJson(WorkoutDraftData(
            familyId = FAMILY_ID, memberId = "mem-1", day = day.toString(), live = true,
            startedAtMs = 1_788_851_100_000L, title = "Unfinished session", ownerUserId = "user-1",
            exercises = listOf(WorkoutDraftExercise(name = "Back squat")),
        )))
    }

    @Test fun ownerSeesStartAndLogOnOverviewWithoutOpeningTheDisclosure() = ownerActions("overview", "Start workout", "Log")
    @Test fun ownerSeesStartAndLogOnStrengthWithoutOpeningTheDisclosure() = ownerActions("strength", "Start workout", "Log")
    @Test fun ownerSeesStartAndLogOnCardioWithoutOpeningTheDisclosure() = ownerActions("cardio", "Start workout", "Log")
    @Test fun ownerSeesStartAndLogOnClassesWithoutOpeningTheDisclosure() = ownerActions("classes", "Start class", "Log class")
    @Test fun ownerSeesStartAndLogOnSportWithoutOpeningTheDisclosure() = ownerActions("sport", "Start workout", "Log")

    private fun ownerActions(view: String, start: String, log: String) {
        render(view)
        compose.onNodeWithText(start, substring = false).assertExists().assertHasClickAction()
        compose.onNodeWithText(log, substring = false).assertExists().assertHasClickAction()
        // The action row opens the logger; nothing here writes on its own.
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun importRouteRidesTheOverviewActionRow() {
        render("overview")
        compose.shows("Import route")
        compose.onNodeWithText("Import route").assertHasClickAction()
    }

    @Test fun strengthDoesNotOfferRouteImport() {
        render("strength")
        compose.shows("Start workout")
        compose.onNodeWithText("Import route", substring = false).assertDoesNotExist()
    }

    // One composition per rule (recipe gotcha 13), so one test per view.
    @Test fun aViewerSeesNoActionRowOnOverview() = viewerHasNoActions("overview")
    @Test fun aViewerSeesNoActionRowOnStrength() = viewerHasNoActions("strength")
    @Test fun aViewerSeesNoActionRowOnCardio() = viewerHasNoActions("cardio")
    @Test fun aViewerSeesNoActionRowOnClasses() = viewerHasNoActions("classes")
    @Test fun aViewerSeesNoActionRowOnSport() = viewerHasNoActions("sport")

    private fun viewerHasNoActions(view: String) {
        render(view, role = "viewer")
        compose.onNodeWithText("Start workout", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Start class", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Log", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Log class", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Import route", substring = false).assertDoesNotExist()
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
    }

    @Test fun aLiveDraftOffersResumeOnOverviewWithoutOpeningTheDisclosure() = resumes("overview")
    @Test fun aLiveDraftOffersResumeOnStrengthWithoutOpeningTheDisclosure() = resumes("strength")
    @Test fun aLiveDraftOffersResumeOnCardioWithoutOpeningTheDisclosure() = resumes("cardio")
    @Test fun aLiveDraftOffersResumeOnClassesWithoutOpeningTheDisclosure() = resumes("classes")
    @Test fun aLiveDraftOffersResumeOnSportWithoutOpeningTheDisclosure() = resumes("sport")

    private fun resumes(view: String) {
        liveDraft()
        render(view)
        compose.awaitText("You have an unfinished live workout")
        compose.onNodeWithText("Resume", substring = false).assertExists().assertHasClickAction()
        compose.onNodeWithText("Discard", substring = false).assertExists()
    }

    /** The header holds at most one row of controls — Exercise's is the view
     *  pills (Overview/Strength/…). The volume-trend window is the `RangeMenu` pill in its own
     *  card's title row, never a header control. */
    @Test fun exerciseHeaderHoldsOnlyTheViewPills() {
        render("overview")
        // The volume trend lives behind the "Workouts, goals & details" disclosure.
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Training volume", substring = true).performScrollTo().assertExists()
        compose.onNode(hasText("Overview") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertExists()
        compose.onNode(hasText("Strength") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertExists()
        compose.onNode(
            hasContentDescription("Time range, 90 days. Change") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG)),
        ).assertDoesNotExist()
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performScrollTo().assertExists()
    }
}
