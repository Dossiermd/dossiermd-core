package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performImeAction
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.WorkoutGoalOut
import com.google.gson.Gson
import java.time.LocalDate
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The three catalogue typeaheads — food, supplement /
 * medication, exercise.
 *
 * Each read the catalogue once per keystroke inside `runCatching { … }.getOrDefault(emptyList())`,
 * so a catalogue that could not be reached (a 503 while the server restarts, a dead link) was
 * indistinguishable from one that had nothing to offer. The screens then ACTED on that false
 * "nothing": the supplement picker offered — and its IME Done key performed — "add it as custom",
 * which turns a coded UNII catalogue item into an uncoded free-text duplicate (no UNII code, no
 * default dose, no ingredient class for `classifySupplement`); the exercise picker offered the same
 * free-text escape; the food picker said "No matches." while the request was still in flight.
 *
 * What is pinned: a failed read is its own state with a retry, never "no matches", and never an
 * offer to add the typed text as custom; Done acts only on a catalogue that ANSWERED "nothing" for
 * the text now typed (not on one still answering); a successful empty answer still offers custom;
 * and the catalogue is asked once per pause in typing, not once per keystroke.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CatalogueTypeaheadTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val supplementCatalog = "$base/supplement-catalog"
    private val foodCatalog = "$base/food-catalog"
    private val exerciseCatalog = "$base/exercise-catalog"
    private val gson = Gson()

    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = MEMBER_ID
        PendingAdd.target = null
        // The workout editor resumes a persisted draft; start without one.
        runBlocking { WorkoutDraftStore.clear(RuntimeEnvironment.getApplication()) }
        api = FakeApi()
            .on("$base/members", """[{"id":"$MEMBER_ID","display_name":"Maya Ellison","is_self":true}]""")
            .on(
                "$base/supplements",
                """[{"id":"existing","member_id":"$MEMBER_ID","kind":"supplement","active":true,"name":"Existing supplement","dose":1,"dose_unit":"tablet","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","nutrients":{}}]""",
            )
            .on("$base/supplement-intakes", "[]")
            .on("$base/usage", """{"default_private":false,"nutrition_units":"metric"}""")
            .on("$base/nutrition-goal", """{"member_id":"$MEMBER_ID","calorie_target":2000,"water_target_ml":2000,"nutrient_targets":{}}""")
            .on("$base/food-entries", "[]")
            .on("$base/measurements", "[]")
            .on("$base/meal-presets", "[]")
            .on("$base/workout-goal", gson.toJson(WorkoutGoalOut(MEMBER_ID)))
    }

    @After fun cleanup() {
        OfflineState.markOnline()
        ActivePerson.memberId = null
        PendingAdd.target = null
        api.stop()
    }

    // --- supplements: the picker whose Done key used to create the duplicate -------------------

    @Test fun aFailedCatalogueReadDoesNotOfferAddAsCustom() {
        api.on(supplementCatalog, """{"detail":"upstream unavailable"}""", statusCode = 503)
        openSupplementSearch()

        field("Search supplements").performTextInput("metformin")
        awaitSettled()

        compose.onNodeWithText("as custom", substring = true).assertDoesNotExist()
        compose.onNodeWithText("No matches", substring = true).assertDoesNotExist()
        compose.onNodeWithText(UNREACHABLE, substring = true).assertExists()

        // The retry is real: the catalogue coming back answers the same query, coded row and all.
        api.on(supplementCatalog, """[{"id":"s1","name":"Metformin","default_dose":500,"default_unit":"mg","unii":"9100L32L2N"}]""")
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText("UNII 9100L32L2N")
        compose.onNodeWithText(UNREACHABLE, substring = true).assertDoesNotExist()
        assertEquals(2, requests(supplementCatalog))
    }

    @Test fun pressingDoneAfterAFailedCatalogueReadDoesNotSwitchToACustomEntry() {
        api.on(supplementCatalog, """{"detail":"upstream unavailable"}""", statusCode = 503)
        openSupplementSearch()

        field("Search supplements").performTextInput("metformin")
        awaitSettled()
        field("Search supplements").performImeAction()
        compose.waitForIdle()

        field("Search supplements").assertExists()
        field("Name").assertDoesNotExist()
    }

    @Test fun pressingDoneBeforeTheCatalogueAnswersDoesNotSwitchToACustomEntry() {
        // A catalogue that has not answered YET has not said "nothing" either.
        api.on(supplementCatalog, "[]", bodyDelayMs = 4_000)
        openSupplementSearch()

        field("Search supplements").performTextInput("metformin")
        field("Search supplements").performImeAction()
        compose.waitForIdle()

        field("Search supplements").assertExists()
        field("Name").assertDoesNotExist()
        compose.onNodeWithText("as custom", substring = true).assertDoesNotExist()
    }

    @Test fun aSuccessfulEmptyAnswerStillOffersAddAsCustom() {
        api.on(supplementCatalog, "[]")
        openSupplementSearch()

        field("Search supplements").performTextInput("Grandma's tonic")
        compose.awaitText("tap to add it as custom")
        field("Search supplements").performImeAction()

        compose.waitUntil(10_000) {
            compose.onAllNodes(dialogField("Name")).fetchSemanticsNodes().isNotEmpty()
        }
        field("Name").assertExists()
        compose.onNodeWithText("Grandma's tonic", substring = false).assertExists()
    }

    @Test fun typingAWordAsksTheCatalogueOnceNotOncePerKeystroke() {
        api.on(supplementCatalog, "[]")
        openSupplementSearch()

        // One character is below the floor: nothing is asked for it.
        field("Search supplements").performTextInput("m")
        compose.mainClock.autoAdvance = false
        // Typing at ~60 ms a key: each keystroke lands inside the previous one's pause.
        for (key in "etfor") {
            field("Search supplements").performTextInput(key.toString())
            compose.mainClock.advanceTimeBy(60)
        }
        compose.mainClock.advanceTimeBy(600)
        compose.waitUntil(10_000) { requests(supplementCatalog) >= 1 }
        // Give any request a keystroke already launched time to reach the server.
        Thread.sleep(500)

        assertEquals(
            "the catalogue must be asked once for \"metfor\", not once per keystroke: ${api.requestUrls.filter { "supplement-catalog" in it }}",
            1,
            requests(supplementCatalog),
        )
        assertTrue(api.requestUrls.single { "supplement-catalog" in it }.contains("q=metfor"))
        compose.mainClock.autoAdvance = true
    }

    // --- X-Catalogue-Scope ---------------------------------------------------------------

    /** The server's scope rule: under three trimmed characters only suggestions are searched. */
    private fun scopedCatalogue(path: String, body: String = "[]") = api.onMethodResponse(path, "GET") { request ->
        val q = request.requestUrl?.queryParameter("q").orEmpty().trim()
        okhttp3.mockwebserver.MockResponse()
            .setResponseCode(200)
            .setHeader("Content-Type", "application/json")
            .setHeader("X-Catalogue-Scope", if (q.length < 3) "suggestions" else "full")
            .setBody(body)
    }

    @Test fun aSuggestionsOnlyAnswerSaysHowToSearchTheFullCatalogue() {
        scopedCatalogue(supplementCatalog)
        openSupplementSearch()

        field("Search supplements").performTextInput("me")
        compose.awaitText(SUGGESTIONS_NOTE)
        // Adding the typed text as custom is still allowed from an answered (suggestions) empty.
        compose.onNodeWithText("tap to add it as custom", substring = true).assertExists()
    }

    @Test fun aFullCatalogueAnswerShowsNoSuggestionsLine() {
        scopedCatalogue(supplementCatalog)
        openSupplementSearch()

        field("Search supplements").performTextInput("metformin")
        compose.awaitText("tap to add it as custom")
        compose.onNodeWithText(SUGGESTIONS_NOTE, substring = false).assertDoesNotExist()
    }

    @Test fun aSuggestionsOnlyFoodSearchDoesNotClaimNoMatches() {
        scopedCatalogue(foodCatalog)
        openFoodSearch()

        field("Search foods").performTextInput("po")
        compose.awaitText(SUGGESTIONS_NOTE)
        compose.onNodeWithText("No matches", substring = true).assertDoesNotExist()
    }

    @Test fun theCatalogueStateRemembersTheAnsweredScope() = runBlocking {
        val search = CatalogueSearch<String>()
        search.search("ab") { CatalogueAnswer(emptyList(), "suggestions") }
        assertTrue(search.suggestionsOnlyFor("ab"))
        assertTrue(search.answeredNothingFor("ab"))
        search.search("abc") { CatalogueAnswer(listOf("abc"), "full") }
        assertTrue(!search.suggestionsOnlyFor("abc"))
        // Below the floor nothing is asked, so nothing is claimed either.
        search.search("a") { error("must not be asked") }
        assertTrue(!search.suggestionsOnlyFor("a"))
        assertEquals("Type 3 or more characters to search the full catalogue.", CATALOGUE_SUGGESTIONS_NOTE)
    }

    // --- food -------------------------------------------------------------------------------

    @Test fun aFailedFoodSearchSaysTheCatalogueCouldNotBeReachedNotNoMatches() {
        api.on(foodCatalog, """{"detail":"upstream unavailable"}""", statusCode = 503)
        openFoodSearch()

        field("Search foods").performTextInput("porridge")
        compose.waitUntil(20_000) { compose.countOf(UNREACHABLE) > 0 || compose.countOf("No matches") > 0 }

        compose.onNodeWithText("No matches", substring = true).assertDoesNotExist()
        compose.onNodeWithText(UNREACHABLE, substring = true).assertExists()
    }

    @Test fun aFoodSearchStillAnsweringSaysSoRatherThanNoMatches() {
        api.on(foodCatalog, "[]", bodyDelayMs = 4_000)
        openFoodSearch()

        field("Search foods").performTextInput("porridge")
        compose.waitUntil(10_000) { requests(foodCatalog) >= 1 }
        compose.waitForIdle()

        compose.onNodeWithText("No matches", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Searching…", substring = false).assertExists()
        // …and once it has answered, the honest "no matches" follows.
        compose.awaitText("No matches")
    }

    // --- exercise ---------------------------------------------------------------------------

    @Test fun aFailedExerciseSearchDoesNotOfferAddAsCustom() {
        api.on(exerciseCatalog, """{"detail":"upstream unavailable"}""", statusCode = 503)
        compose.renderScreen { ExerciseScreen(api.repository(), testSession()) }
        compose.awaitText("Start workout")
        compose.onNodeWithText("Start workout", substring = false).performScrollTo().performClick()
        compose.awaitText("Search exercises to add")

        compose.onNodeWithText("Search exercises to add").performScrollTo().performTextInput("Bench")
        compose.waitUntil(20_000) { compose.countOf(UNREACHABLE) > 0 || compose.countOf("as custom") > 0 }

        compose.onNodeWithText("Add \"Bench\" as custom", substring = false).assertDoesNotExist()
        compose.onNodeWithText(UNREACHABLE, substring = true).assertExists()
    }

    // --- harness ----------------------------------------------------------------------------

    private fun openSupplementSearch() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "supplement",
                preselectMemberId = MEMBER_ID,
                day = LocalDate.of(2026, 9, 7),
            )
        }
        compose.awaitText("Existing supplement")
        compose.onNodeWithText("Add supplement", substring = false).performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodes(dialogField("Search supplements")).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun openFoodSearch() {
        val session = testSession(onboarding = mapOf("welcome" to "done", "nutrition" to "done"))
        val vm = testViewModel(api.repository())
        compose.renderScreen { NutritionScreen(vm, session, currentDay = "2026-08-30") }
        compose.waitUntil(20_000) {
            compose.onAllNodes(androidx.compose.ui.test.hasContentDescription("Add to Breakfast"))
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Add to Breakfast").performScrollTo().performClick()
        compose.awaitText("Log food")
    }

    /** Wait until the supplement picker has settled on SOME answer to the query, fixed or not. */
    private fun awaitSettled() = compose.waitUntil(20_000) {
        compose.countOf(UNREACHABLE) > 0 || compose.countOf("as custom") > 0
    }

    private fun dialogField(label: String) =
        hasText(label, substring = false) and
            SemanticsMatcher.keyIsDefined(SemanticsProperties.EditableText) and
            hasAnyAncestor(isDialog())

    private fun field(label: String) = compose.onNode(dialogField(label))

    private fun requests(path: String) = api.requests.count { it == "GET $path" }

    private companion object {
        const val MEMBER_ID = "mem-1"
        const val UNREACHABLE = "Couldn't reach the catalogue"
        const val SUGGESTIONS_NOTE = "Type 3 or more characters to search the full catalogue."
    }
}
