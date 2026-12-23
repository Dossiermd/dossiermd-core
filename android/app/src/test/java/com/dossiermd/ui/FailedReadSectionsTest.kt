package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.CycleLogOut
import com.dossiermd.data.NutritionGoalUpdate
import com.dossiermd.data.WorkoutSessionOut
import com.dossiermd.ui.design.sectionReadError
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
 * The sections inside a screen that used to say "none", "0" or nothing at all after a failed read.
 * [FailedReadEmptyStateTest] covers whole screens. Each test fails one read, checks that the
 * section says so and does not make its empty claim, then retries and checks the claim comes back.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FailedReadSectionsTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)

    private fun reset() {
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(RuntimeEnvironment.getApplication()) }
    }

    @Before fun setup() {
        reset()
        api = FakeApi().withEmptyAssessments()
        member("1950-01-15")
        api.on("$base/usage", "{}")
        api.on("$base/cycle-preference", """{"member_id":"mem-1"}""")
        api.on("$base/cycle-logs", CYCLE_LOG)
    }

    @After fun teardown() { api.stop(); reset() }

    private fun member(born: String) {
        val json = """{"id":"mem-1","display_name":"Maya Ellison","is_self":true,"sex":"female","birth_date":"$born"}"""
        api.on("$base/members", "[$json]")
        api.on("$base/members/mem-1", json)
    }

    private fun absent(text: String) = compose.onNodeWithText(text, substring = true).assertDoesNotExist()

    /** Taps the "Try again" that belongs to [subject]: the nearest one below its sentence. */
    private fun retry(subject: String) {
        // A section landing above moves the page, and the tap would miss.
        compose.settleFakeApi()
        val sentence = compose.onNodeWithText(sectionReadError(subject)).performScrollTo().getUnclippedBoundsInRoot()
        val buttons = compose.onAllNodesWithText("Try again")
        val index = buttons.fetchSemanticsNodes().indices.first { buttons[it].getUnclippedBoundsInRoot().top >= sentence.top }
        buttons[index].assertHasClickAction().performScrollTo().performClick()
    }

    private fun failsThenRecovers(path: String, subject: String, claim: String, good: String = "[]") {
        compose.awaitText(sectionReadError(subject))
        absent(claim)
        api.on(path, good)
        retry(subject)
        compose.awaitText(claim)
    }

    private fun person(tab: String? = null) {
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}, today = today) }
        tab?.let { compose.awaitText(it); compose.settleFakeApi(); compose.onNodeWithText(it).performClick() }
    }

    // --- Person ------------------------------------------------------------------------------

    @Test fun personVitalsNeverSayNoneAfterAFailedReading() {
        api.on("$base/measurements", "{}", 503)
        person()
        failsThenRecovers("$base/measurements", "this person's measurements", "No readings or lab results yet.")
    }

    @Test fun personVitalsNeverSayNoneAfterFailedLabs() {
        api.on("$base/lab-panels", "{}", 503)
        person()
        compose.awaitText(sectionReadError("this person's lab results"))
        absent("No readings or lab results yet.")
    }

    @Test fun personSleepCardSaysItFailed() {
        api.on("$base/sleep-entries", "{}", 503)
        person()
        compose.awaitText(sectionReadError("this person's sleep"))
        absent("No sleep logged")
    }

    @Test fun personNutritionCardSaysItFailed() {
        api.on("$base/food-entries", "{}", 503)
        person()
        compose.awaitText(sectionReadError("this person's food diary"))
    }

    @Test fun personExerciseCardSaysItFailed() {
        api.on("$base/workout-sessions", "{}", 503)
        person()
        compose.awaitText(sectionReadError("this person's workouts"))
        absent("No workouts logged yet.")
    }

    @Test fun personDocumentsNeverSayNoneAfterAFailedRead() {
        api.on("$base/documents", "{}", 503)
        person("Docs")
        failsThenRecovers("$base/documents", "this person's documents", "No documents yet.")
    }

    /** The picked condition also limits what is shared with a doctor, so a failed read never drops it. */
    @Test fun aFailedConditionsReadKeepsThePickedDocumentLimit() {
        api.on("$base/documents", DOCUMENT)
        api.on("$base/records", ASTHMA)
        person("Docs")
        compose.awaitText("Asthma")
        compose.settleFakeApi()
        compose.onNodeWithText("Asthma").performScrollTo().performClick()
        compose.awaitText("Share these with a physician")

        // Another tab drops the read, so coming back asks again.
        compose.settleFakeApi()
        compose.onNodeWithText("Vitals").performScrollTo().performClick()
        compose.waitUntilGone("Share these with a physician")
        api.on("$base/records", "{}", 503)
        compose.settleFakeApi()
        compose.onNodeWithText("Docs").performScrollTo().performClick()
        compose.awaitText(sectionReadError("this person's conditions"))
        compose.awaitText("Share these with a physician")
        absent("Share documents with a physician")

        // The filter still applies, so it is named and can be cleared.
        compose.awaitText("Showing only documents for the conditions you picked.")
        compose.settleFakeApi()
        compose.onNodeWithText("All").performScrollTo().performClick()
        compose.awaitText("Share documents with a physician")
    }

    @Test fun caregiverOverviewSeparatesFailedReadsFromNone() {
        api.on("$base/supplements", "{}", 503)
        api.on("$base/records", "{}", 503)
        api.on("$base/events", "{}", 503)
        person("Profile")
        compose.awaitText(sectionReadError("this person's falls and incidents"))
        compose.awaitText(sectionReadError("this person's medications"))
        compose.awaitText(sectionReadError("this person's appointments"))
        absent("0 active")
        absent("None scheduled")

        api.on("$base/events", "[]")
        retry("this person's appointments")
        compose.awaitText("None scheduled")
        // One answer never stands in for the others.
        compose.onNodeWithText(sectionReadError("this person's falls and incidents")).assertExists()
    }

    // --- Me ----------------------------------------------------------------------------------

    @Test fun meNeverSaysNoMedicationsAfterAFailedRead() {
        api.on("$base/supplements", "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen { MeScreen(vm, testSession(), {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, today = today, hour = 14) }
        failsThenRecovers("$base/supplements", "your medications and supplements", "No active medications or supplements.")
    }

    // --- Nutrition and exercise ----------------------------------------------------------------

    @Test fun savedMealsNeverSayNoneAfterAFailedRead() {
        api.on("$base/meal-presets", "{}", 503)
        api.on("$base/nutrition-goal", """{"member_id":"mem-1"}""")
        val vm = testViewModel(api.repository())
        api.on("$base/food-entries", FOOD)
        compose.renderScreen { NutritionScreen(vm, testSession(), currentDay = today.toString()) }
        failsThenRecovers("$base/meal-presets", "your saved meals", "No saved meals yet.")
    }

    // Saving targets or meal slots replaces the whole record, so neither editor may open on an
    // unread goal. Twins: web NutritionPage.test.tsx/NutrientsCard.test.tsx ↔ iOS FailedReadEmptyStateTests.
    @Test fun targetsAndMealSlotsStayShutUntilTheSavedGoalIsRead() {
        api.on("$base/nutrition-goal", "{}", 503)
        api.on("$base/food-entries", FOOD)
        val vm = testViewModel(api.repository())
        compose.renderScreen { NutritionScreen(vm, testSession(), currentDay = today.toString()) }
        compose.awaitText("Couldn't load targets")
        compose.settleFakeApi()
        compose.onNodeWithText("Meal slots").assertIsNotEnabled()
        compose.onNodeWithText("Couldn't load targets").assertHasNoClickAction()
        // The nutrients card's own way in.
        compose.onNode(hasText("Targets") and hasClickAction()).assertIsNotEnabled()

        api.on("$base/nutrition-goal", GOAL)
        compose.onAllNodesWithText("Try again").onFirst().performScrollTo().performClick()
        compose.awaitText("1,700 kcal")
        compose.settleFakeApi()
        compose.onNodeWithText("Meal slots").performScrollTo().performClick()
        compose.awaitText("Feed 1")
        api.onMethod("$base/nutrition-goal", "PUT", GOAL, 200)
        api.on("$base/nutrition-goal", "{}", 503)
        compose.onNodeWithText("Save").performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "PUT" } }
        val body = Gson().fromJson(api.requestBodies.first { it.first == "PUT" }.third, NutritionGoalUpdate::class.java)
        assertEquals(NutritionGoalUpdate(1700, 90, 180, 55, 2600, "eu", mapOf("iron_mg" to 18.0), listOf("Feed 1", "Feed 2")), body)

        // The re-read after that save failed: the retained values could overwrite newer ones.
        compose.awaitText("Using your last saved targets.")
        compose.onNodeWithText("Meal slots").assertIsNotEnabled()
    }

    @Test fun firstRunGoalsStayShutUntilTheSavedGoalIsRead() {
        api.on("$base/nutrition-goal", "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen { NutritionScreen(vm, testSession(), currentDay = today.toString()) }
        compose.awaitText("Couldn't load your targets.")
        compose.settleFakeApi()
        val start = compose.onNode(hasText("Set your daily goals") and hasClickAction())
        start.assertIsNotEnabled()
        api.on("$base/nutrition-goal", GOAL)
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.settleFakeApi()
        start.assertIsEnabled().performScrollTo().performClick()
        compose.awaitText("Daily nutrition targets")
        compose.onNodeWithText("1700").assertExists()
    }

    @Test fun exerciseNeverSaysNothingLoggedAfterAFailedHistory() {
        api.on("$base/workout-goal", """{"member_id":"mem-1"}""")
        api.on("$base/workout-sessions", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = today) }
        openExerciseDetails()
        compose.awaitText(sectionReadError("this person's workouts"))
        absent("No workouts logged yet")
        absent("Nothing logged today yet.")
        // The range decides how much the failed read asks for, so it stays.
        compose.shows("Training volume")
        absent("Log strength workouts to see your volume trend.")
    }

    @Test fun exerciseRoutinesSayTheyFailed() {
        api.on("$base/workout-goal", """{"member_id":"mem-1"}""")
        api.on("$base/workout-sessions", WORKOUTS)
        api.on("$base/workout-routines", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = today) }
        openExerciseDetails()
        compose.settleFakeApi()
        compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        compose.awaitText(sectionReadError("your routines and plans"))
    }

    @Test fun muscleSetsSayTheCatalogueFailed() {
        api.on("$base/workout-goal", """{"member_id":"mem-1"}""")
        api.on("$base/workout-sessions", WORKOUTS)
        api.on("$base/exercise-catalog", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "strength", todayDate = today) }
        compose.awaitText(sectionReadError("the muscles worked"))
    }

    private fun openExerciseDetails() {
        compose.awaitText("Workouts, goals & details")
        compose.settleFakeApi()
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
    }

    // --- Cycle and growth ------------------------------------------------------------------------

    private fun cycle() {
        member("1990-01-15")
        val vm = testViewModel(api.repository())
        compose.renderScreen { CycleScreen(vm, testSession()) }
    }

    private val basisFailed = "Your pregnancies or cycle settings could not be loaded"

    /** A failed pregnancy read is not "not pregnant". */
    @Test fun cycleWithholdsPredictionsAfterAFailedPregnancyRead() {
        api.on("$base/pregnancies", "{}", 503)
        cycle()
        compose.awaitText(basisFailed)
        absent("Cycle insights")
        absent("Your last logged period started")
        api.on("$base/pregnancies", "[]")
        compose.settleFakeApi()
        compose.onAllNodesWithText("Try again").onFirst().performScrollTo().performClick()
        compose.waitUntilGone(basisFailed)
    }

    /** Saving replaces the stored settings, so a blank form after a failed read would erase them. */
    @Test fun cycleSettingsStayClosedAfterAFailedRead() {
        api.on("$base/cycle-preference", "{}", 503)
        cycle()
        compose.awaitText(basisFailed)
        // The day count needs no settings, which never load offline; it follows the pregnancies.
        val period = analyzeCycles(listOf(CycleLogOut("c1", "mem-1", "2026-09-01", flow = "medium")), today = today())
        compose.awaitText("Day ${period.currentCycleDay}. Your last logged period started")
        absent("Likely")
        compose.settleFakeApi()
        compose.onNodeWithText("Cycle tools").performScrollTo().performClick()
        compose.awaitText(sectionReadError("your cycle settings"))
    }

    @Test fun cycleDayStaysHiddenInPregnancyWhenTheSettingsFail() {
        api.on("$base/pregnancies", """[{"id":"p1","member_id":"mem-1","active":true}]""")
        api.on("$base/cycle-preference", "{}", 503)
        cycle()
        compose.awaitText(basisFailed)
        compose.settleFakeApi()
        absent("Your last logged period started")
    }

    @Test fun cycleHistoryFailureNeverSaysNoEntries() {
        api.on("$base/cycle-logs", "{}", 503)
        cycle()
        compose.awaitText("Your cycle history could not be loaded")
        absent("No entries yet")
        absent("Log a few periods")
    }

    @Test fun cycleReminderIsNotOfferedAfterAFailedRead() {
        api.on("$base/events", "{}", 503)
        cycle()
        compose.awaitText("Cycle tools")
        compose.settleFakeApi()
        compose.onNodeWithText("Cycle tools").performScrollTo().performClick()
        failsThenRecovers("$base/events", "your cycle reminders", "Remind me daily")
    }

    /** The birth date is unknown after a failed people read, not missing. */
    @Test fun growthNeverAsksForABirthDateAfterAFailedPeopleRead() {
        ActivePerson.memberId = "mem-1"
        api.on("$base/members", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { GrowthScreen(repo, testSession()) }
        compose.awaitText("Couldn't load this list")
        absent("date of birth")
    }

    // --- Journal, treatment, notifications, sharing, connections -------------------------------

    @Test fun journalNeverSaysNoConditionsAfterAFailedRead() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true,"user_id":"user-1","journal_visibility":"private"}]""")
        api.on("$base/records", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { JournalScreen(repo, testSession(), todayDate = today) }
        openJournalDetails()
        failsThenRecovers("$base/records", "this person's conditions", "No conditions recorded for this person yet.")
    }

    private fun openJournalDetails() {
        compose.awaitText("Tags & linked conditions")
        compose.settleFakeApi()
        compose.onNodeWithText("Tags & linked conditions", substring = true).performScrollTo().performClick()
    }

    @Test fun treatmentSectionSaysItFailedInsteadOfHiding() {
        api.on("$base/treatment-cycles", "{}", 503)
        val repo = api.repository()
        compose.renderScreen {
            Column(Modifier.verticalScroll(rememberScrollState())) { TreatmentsPersonSection(repo, FAMILY_ID, "mem-1") }
        }
        compose.awaitText(sectionReadError("this person's treatment cycles"))
        api.on("$base/treatment-cycles", "[]")
        retry("this person's treatment cycles")
        compose.waitUntilGone(sectionReadError("this person's treatment cycles"))
    }

    @Test fun reminderDialogSaysItFailedInsteadOfLoadingForever() {
        api.on("$base/notifications", """[{"id":"n1","kind":"reminder","title":"Take Metformin","read":false,"due_on":"2026-09-07","event_type":"supplement","supplement_id":"m1","member_id":"mem-1"}]""")
        api.on("$base/supplements", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { NotificationsScreen(repo, testSession(), {}, {}) }
        compose.awaitText("Take Metformin")
        compose.settleFakeApi()
        compose.onNodeWithText("Take Metformin", substring = false).performClick()
        compose.awaitText(sectionReadError("this regimen"))
        compose.onNode(hasText("Try again") and hasAnyAncestor(isDialog())).assertHasClickAction()
    }

    /** Without the list a person cannot share less than the whole profile, so they must be told. */
    @Test fun doctorSharingSaysTheConditionLimitFailed() {
        api.on("$base/records", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { DoctorSharingFlow(repo, testSession(), DoctorSharingPreset("mem-1", null, emptyList(), null, null), {}) }
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Continue", substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.settleFakeApi()
        compose.onNodeWithText("Continue", substring = false).performClick()
        compose.awaitText(sectionReadError("this person's conditions"))
        absent("Limit to conditions (optional)")
        api.on("$base/records", ASTHMA)
        compose.settleFakeApi()
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Limit to conditions (optional)")
    }

    @Test fun linkingPeopleSaysItFailed() {
        api.on("units/$FAMILY_ID/connections",
            """[{"id":"c1","status":"accepted","direction":"incoming","other_family_id":"fam-2","other_family_name":"Nguyen household"}]""")
        api.on("units/$FAMILY_ID/connection-code", """{"exists":false}""")
        api.on("$base/members", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }
        compose.awaitText("People and access")
        compose.settleFakeApi()
        compose.onNodeWithText("People and access").performScrollTo().performClick()
        compose.awaitText("Manage links")
        compose.settleFakeApi()
        compose.onNodeWithText("Manage links").performScrollTo().performClick()
        compose.awaitText(sectionReadError("who can be linked"))
        assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    private fun androidx.compose.ui.test.junit4.ComposeContentTestRule.waitUntilGone(text: String) = waitUntil(20_000) { countOf(text) == 0 }

    private companion object {
        const val CYCLE_LOG = """[{"id":"c1","member_id":"mem-1","logged_on":"2026-09-01","flow":"medium","symptoms":[]}]"""
        const val ASTHMA = """[{"id":"r1","member_id":"mem-1","record_type":"condition","title":"Asthma"}]"""
        const val DOCUMENT = """[{"id":"d1","member_id":"mem-1","filename":"spirometry.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"letter","size_bytes":4096,"parse_status":"parsed","linked_record_ids":["r1"],"tags":[]}]"""
        const val GOAL = """{"member_id":"mem-1","calorie_target":1700,"protein_g":90,"carbs_g":180,"fat_g":55,"water_target_ml":2600,"dri_preset":"eu","nutrient_targets":{"iron_mg":18},"meals":["Feed 1","Feed 2"]}"""
        const val FOOD = """[{"id":"f1","member_id":"mem-1","logged_on":"2026-09-07","meal":"lunch","name":"Soup","quantity":1,"nutrients":{"calories":200}}]"""
        val WORKOUTS: String = Gson().toJson(listOf(WorkoutSessionOut("w1", "mem-1", "2026-09-05", duration_min = 40.0)))
    }
}
