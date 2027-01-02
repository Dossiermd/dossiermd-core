package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.design.sectionReadError
import com.google.gson.Gson
import java.time.LocalDate
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

/**
 * The "a failed read renders as the empty state" bug class, swept across the app.
 *
 * Found on Nutrition: the first-run `PageSetup` was keyed on
 * `entries != null`, which is ALSO true when the read failed — so one water tap captured offline
 * (which marks the app known-offline, failing the very next read) threw the page back to "Set your
 * daily goals" and took the "Saved offline" receipt with it.
 *
 * It was never confined there. Everywhere a screen derives a list with `getOrNull().orEmpty()` and
 * then asks `isEmpty()`, a failed read is indistinguishable from a person who has recorded nothing
 * — and the answer is then stated as a fact about them ("No current medications", "None recorded",
 * "No period logged yet") or, worse, as an invitation to create the thing that already exists
 * ("Start tracking", "Set your daily goals"). Now that EVERY screen re-reads while known-offline
 * after a capture, that is one tap away on a phone with no signal.
 *
 * Each test seeds a failing read and pins three things at once:
 *   1. the failure is SAID, in the place the empty copy would have been;
 *   2. the first-run / "nothing here yet" copy is NOT shown;
 *   3. the retry actually re-reads — and where the re-read succeeds with genuinely no data, the
 *      empty state comes back, so the fix is a distinction and not a deletion.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FailedReadEmptyStateTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private val day = "2026-08-30"
    private val today = LocalDate.of(2026, 9, 7)
    private val member = MemberDto("mem-1", "Maya Ellison", is_self = true, sex = "female", birth_date = "2024-01-15")
    private val activePregnancy =
        """{"id":"p1","member_id":"mem-1","due_date":"2026-12-17","last_period_date":"2026-03-12","started_on":"2026-03-12","active":true}"""

    @Before fun setup() {
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        ShadowToast.reset()
        api = FakeApi().withEmptyAssessments()
        api.on("$base/members", gson.toJson(listOf(member)))
        api.on("$base/members/mem-1", gson.toJson(member))
        api.on("$base/usage", "{}")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        ShadowToast.reset()
    }

    private fun absent(text: String) = compose.onNodeWithText(text, substring = true).assertDoesNotExist()


    // --- Person: the clinical lists -----------------------------------------
    //
    // These lists all resolve through the shared `ListState`, which has always ACCEPTED an
    // `onRetry` and rendered a "Try again" when given one — ~46 call sites simply never passed
    // it, so a failed read drew the default retry-less error, or worse the empty copy.
    //
    // NOTE on every retry assertion below: `load` deliberately RETAINS the previous result across
    // a key change, so the error copy is still on screen for a frame or two after the tap. Await
    // the success copy; never synchronously assert the error is gone.

    private fun personSession() = testSession()

    /**
     * "None recorded." about an ALLERGY is the one empty state in this app that can get someone
     * hurt — it is read by whoever is about to give a medication. It must never be a guess.
     */
    @Test fun personAllergyReadFailureOffersRetryInsteadOfNoneRecorded() {
        api.on("$base/records", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { PersonScreen(testViewModel(repo), personSession(), "mem-1", {}, today = today) }

        // The records/allergies card lives on the Profile sub-tab, not the default Vitals one.
        compose.awaitText("Profile"); compose.onNodeWithText("Profile").performClick()
        compose.awaitText("Couldn't load this list")
        absent("None recorded.")

        api.on("$base/records", "[]")
        compose.onAllNodesWithText("Try again").onFirst().performScrollTo().performClick()
        compose.awaitText("None recorded.")
        // Nor does a list that lacks private entries prove there is none.
        PrivateOmitted.note("/$base/records?member_id=mem-1", omitted = true)
        compose.awaitText(PRIVATE_NONE_SHOWN)
        absent("None recorded.")
        PrivateOmitted.clear()
    }

    /** "No medications yet." on a failed read invites someone to conclude there are none. */
    @Test fun personMedicationStackReadFailureNeverReadsAsNoMedicationsYet() {
        // One status code for the whole path, so BOTH stacks (kind=medication and
        // kind=supplement) fail — they are one component with two callers.
        api.on("$base/supplements", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { PersonScreen(testViewModel(repo), personSession(), "mem-1", {}, today = today) }

        compose.awaitText("Meds")
        compose.onNodeWithText("Meds").performClick()
        compose.awaitText("Couldn't load this list")
        absent("No medications yet.")
        absent("No active medications recorded.")
        // The REGRESSION half: the default error already said "Couldn't load this list" before
        // the fix. What was missing — for ~46 call sites — was any way forward.
        compose.onAllNodesWithText("Try again").onFirst().assertExists()
    }

    /** A hereditary-risk failure must not read as "no conditions among blood relatives". */
    @Test fun personHereditaryRiskFailureDoesNotClaimNoBloodRelativeConditions() {
        api.on("$base/members/mem-1/hereditary-risk", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { PersonScreen(testViewModel(repo), personSession(), "mem-1", {}, today = today) }

        compose.awaitText("Profile"); compose.onNodeWithText("Profile").performClick()
        compose.awaitText("Couldn't load this list")
        absent("No hereditary conditions among blood relatives.")

        api.on("$base/members/mem-1/hereditary-risk", "[]")
        compose.onAllNodesWithText("Try again").onFirst().performScrollTo().performClick()
        compose.awaitText("No hereditary conditions among blood relatives.")
    }

    // --- The other clinical lists --------------------------------------------

    /** A failed episode history used to read as "No episodes logged." */
    @Test fun episodeHistoryReadFailureIsRetryable() {
        api.on("$base/episodes", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { EpisodesScreen(repo, testSession(), todayDate = today) }

        compose.awaitText("Couldn't load this list")
        absent("No episodes logged.")

        api.on("$base/episodes", "[]")
        compose.onAllNodesWithText("Try again").onFirst().performScrollTo().performClick()
        compose.awaitText("No episodes logged.")
    }

    /** A failed treatment read used to draw the "No treatments tracked" first-run preview. */
    @Test fun treatmentCycleReadFailureIsRetryable() {
        api.on("$base/treatment-cycles", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { TreatmentScreen(repo, testSession(), todayDate = today) }

        compose.awaitText("Couldn't load this list")
        absent("No treatments tracked")
        compose.onAllNodesWithText("Try again").onFirst().assertExists()
    }

    /**
     * The REMINDERS screen, not the calendar.
     *
     * `CalendarScreen` has a hand-rolled "Retry calendar" button, but it is gated on
     * `calendarLayout` — so on the reminders surface, which carries medication and
     * treatment-infusion reminders, a failed events read landed in the default retry-less error.
     * One verifier wanted this classified exempt BECAUSE that button exists; it is unreachable here.
     */
    @Test fun reminderEventReadFailureIsRetryable() {
        api.on("$base/events", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { RemindersScreen(repo, testSession(), todayDate = today) }

        compose.awaitText("Couldn't load this list")
        compose.onAllNodesWithText("Try again").onFirst().assertExists()
    }

    // --- Screening: the most dangerous instance of the coerced-empty-list shape ----------------

    /**
     * `screeningPlan` takes the hereditary list as an argument, and a coerced empty list means
     * "no family history" — which downgrades a first-degree family history to the
     * ordinary-population recall interval and then STATES that interval as a recommendation.
     *
     * The plan is now WITHHELD instead. A screen with no advice is recoverable; wrong advice on a
     * cancer-screening interval is not.
     */
    @Test fun screeningHereditaryFailureWithholdsThePlanRatherThanDowngradingIt() {
        api.on("$base/events", "[]")
        api.on("$base/members/mem-1/hereditary-risk", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ScreeningScreen(repo, testSession()) }

        compose.awaitText("The screening plan is withheld")
        // "Details & scheduling" is the one control the plan body renders unconditionally, so it is
        // the honest proxy for "the plan is on screen". ("Suggested for …" sits behind
        // `showDetails || applicable.isEmpty()`, which depends on the member's age.)
        absent("Details & scheduling")

        // …and a read that SUCCEEDS with genuinely no family history still gets a plan, so this is
        // a distinction between two answers rather than a deleted screen.
        api.on("$base/members/mem-1/hereditary-risk", "[]")
        compose.onAllNodesWithText("Try again").onFirst().performScrollTo().performClick()
        compose.awaitText("Details & scheduling")
    }

    /** A failed ROSTER read used to spin for ever, because the member id came from the session. */
    @Test fun screeningRosterFailureSaysSoInsteadOfSpinning() {
        api.on("$base/members", "{}", 503)
        api.on("$base/events", "[]")
        val repo = api.repository()
        compose.renderScreen { ScreeningScreen(repo, testSession()) }

        compose.awaitText("Couldn't load this person's details.")
    }

    // --- Pregnancy ---------------------------------------------------------------------------

    /**
     * The worst instance found in the sweep: a failed pregnancy read used to land on the very same
     * "Start tracking" form as a person who has never tracked one — inviting a SECOND pregnancy
     * record over the top of the live one it simply could not read.
     */
    @Test fun pregnancyReadFailureOffersRetryInsteadOfTheStartTrackingForm() {
        api.on("$base/pregnancies", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { PregnancyScreen(repo, testSession(), currentDay = day) }

        compose.awaitText("Could not load pregnancy tracking")
        absent("Start tracking")
        absent("Estimated due date")

        // The retry re-reads — and a read that SUCCEEDS with no pregnancy is still allowed to
        // offer the form, so this is a distinction between two answers, not a deleted state.
        api.on("$base/pregnancies", "[]")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Start tracking")
        absent("Could not load pregnancy tracking")
    }

    /** "No logs yet." is a statement about this pregnancy; a failed log read may not make it. */
    @Test fun pregnancyLogReadFailureSaysSoRatherThanNoLogsYet() {
        api.on("$base/pregnancies", "[$activePregnancy]")
        api.on("$base/pregnancy-logs", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { PregnancyScreen(repo, testSession(), currentDay = day) }

        compose.awaitText("Recent logs could not be loaded.")
        absent("No logs yet.")

        api.on("$base/pregnancy-logs", "[]")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("No logs yet.")
    }

    // --- Cycle -------------------------------------------------------------------------------

    /**
     * `analyzeCycles` over an empty list reports "no period logged yet" and blanks every
     * prediction, so a failed history read presented as a confident clinical answer. Logging stays
     * available throughout — it is the ANSWER that is withheld, not the ability to record one.
     */
    @Test fun cycleHistoryReadFailureWithholdsThePredictionWithoutRemovingTheFirstRunCopy() {
        api.on("$base/cycle-logs", "{}", 503)
        api.on("$base/events", "[]")
        api.on("$base/pregnancies", "[]")
        api.on(
            "$base/cycle-preference",
            """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""",
        )
        val vm = testViewModel(api.repository())
        compose.renderScreen { CycleScreen(vm, testSession(), currentDay = day) }

        compose.awaitText("Your cycle history could not be loaded")
        absent("Log your most recent period")
        absent("No period logged yet.")
        // Logging a day is still offered — the page withholds its answer, not its purpose.
        // (Section-card titles go through SectionLabel, which uppercases; assert on a chip.)
        compose.onNodeWithText("Bleeding", substring = false).assertExists()

        api.on("$base/cycle-logs", "[]")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Log your most recent period")
        absent("Your cycle history could not be loaded")
    }

    private val cycleLog = """[{"id":"c1","member_id":"mem-1","logged_on":"2026-09-01","flow":"medium"}]"""
    private val onThePill =
        """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":true}"""

    /**
     * The Person page's cycle card reads the preference as well as the logs. A failed preference
     * read was taken as "no suppression" — a "Fertile window" told to someone on the pill — so the
     * card draws only once the preference is known, and a failure says so (Today's rule).
     */
    @Test fun personCycleCardSaysAFailedPreferenceReadRatherThanPredictingWithoutIt() {
        api.on("$base/cycle-logs", cycleLog)
        api.on("$base/pregnancies", "[]")
        api.on("$base/cycle-preference", "{}", 503)
        api.on("$base/nutrition-goal", """{"member_id":"mem-1"}""")
        val repo = api.repository()
        compose.renderScreen { PersonScreen(testViewModel(repo), personSession(), "mem-1", {}, today = today) }

        compose.awaitText("This person's cycle summary couldn't be loaded.")
        absent("Last entry")

        api.on("$base/cycle-preference", onThePill)
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Last entry")
        absent("This person's cycle summary couldn't be loaded.")
    }

    /** A failed pregnancy read is not "not pregnant": it would predict a period for someone who is. */
    @Test fun personCycleCardSaysAFailedPregnancyReadRatherThanPredictingWithoutIt() {
        api.on("$base/cycle-logs", cycleLog)
        api.on("$base/pregnancies", "{}", 503)
        api.on("$base/cycle-preference", onThePill)
        // A nutrition card that failed too would offer a second Try again.
        api.on("$base/nutrition-goal", """{"member_id":"mem-1"}""")
        val repo = api.repository()
        compose.renderScreen { PersonScreen(testViewModel(repo), personSession(), "mem-1", {}, today = today) }

        compose.awaitText("This person's cycle summary couldn't be loaded.")
        absent("Last entry")

        api.on("$base/pregnancies", "[]")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Last entry")
    }

    // --- Condition hub -----------------------------------------------------------------------

    /** "No current medications" is a clinical statement. Only a successful read may make it. */
    @Test fun conditionHubMedicationReadFailureNeverReadsAsNoCurrentMedications() {
        api.on(
            "$base/records",
            """[{"id":"rec-pots","member_id":"mem-1","record_type":"condition","occurred_on":"2023-05-01","title":"Postural orthostatic tachycardia (POTS)"}]""",
        )
        api.on("$base/supplements", "{}", 503)
        api.on("$base/measurements", "[]")
        api.on("$base/documents", "[]")
        api.on("$base/episodes", "[]")
        api.on("$base/events", "[]")
        api.on("$base/condition-pack-catalog", """{"packs":[]}""")
        api.on("$base/members/mem-1/orthostatic-summary", """{"count":0,"threshold":30,"trend":[]}""")
        val repo = api.repository()
        compose.renderScreen { HubTestPanels(repo, testSession(), recordId = "rec-pots") }

        compose.awaitText("This person's medications could not be loaded")
        absent("No current medications.")

        api.on("$base/supplements", "[]")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("No current medications.")
    }

    // --- Me ----------------------------------------------------------------------------------

    /**
     * "None recorded." about an allergy is the one empty state in the app that can get someone
     * hurt if it is really a failed read — and it sat one `getOrNull().orEmpty()` away from being
     * exactly that.
     */
    @Test fun meAllergyAndCalendarReadFailuresAreNotReportedAsNothingRecorded() {
        api.onQuery(
            "$base/supplements", mapOf("kind" to "medication"),
            """[{"id":"med","member_id":"mem-1","kind":"medication","name":"Sumatriptan","active":true,"dose":50,"dose_unit":"mg","frequency":"as_needed"}]""",
        )
        api.onQuery("$base/supplements", mapOf("kind" to "supplement"), "[]")
        api.on("$base/records", "{}", 503)
        api.on("$base/events", "{}", 503)
        api.on("$base/sleep-entries", "[]")
        api.on("$base/assessments", "[]")
        api.on("$base/metric-ranges", "[]")
        api.on("$base/measurements", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 892) {
            MeScreen(vm, testSession(), {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, today = today, hour = 14)
        }

        compose.awaitText("Sumatriptan")
        compose.onNodeWithText("More about your health").performScrollTo().performClick()

        compose.awaitText(sectionReadError("your allergies"))
        absent("None recorded.")
        compose.onNodeWithText(sectionReadError("your calendar")).assertExists()
        absent("Nothing scheduled.")
    }

    // --- Growth ------------------------------------------------------------------------------

    /** A blank growth axis plus "no readings in range yet" is the same picture as a lost read. */
    @Test fun growthReadFailureDoesNotClaimNoReadingsInRange() {
        api.on("$base/measurements", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { GrowthScreen(repo, testSession()) }

        compose.awaitText("This person's growth readings could not be loaded")
        absent("readings in range yet.")

        api.on("$base/measurements", "[]")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("No weight-for-age readings in range yet.")
    }

    // --- Assessments (the person-screen card) ------------------------------------------------

    /** The empty copy here is an invitation to record a first score — over one that exists. */
    @Test fun personAssessmentsReadFailureDoesNotInviteAFirstAssessment() {
        api.on("$base/assessments", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", editable = true) }

        compose.awaitText("We can't tell you about this person's assessments yet — this didn't load. Nothing has been lost.")
        absent("No assessments yet")

        // The card renders standalone here, so there is no scrolling ancestor to scroll within.
        api.on("$base/assessments", "[]")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("No assessments yet")
    }

    // --- Medical history ---------------------------------------------------------------------

    /**
     * The subtler shape: records read fine and are genuinely empty, so the first-run wizard was
     * offered — and it `return`s before the branch that would have reported the EPISODES read
     * failing, so the failure was swallowed entirely. The wizard is offered only when nothing in
     * the timeline is in doubt.
     */
    @Test fun medicalHistoryFirstRunWaitsForTheWholeTimelineNotJustTheRecords() {
        api.on("$base/records", "[]")
        api.on("$base/episodes", "{}", 503)
        api.on("$base/events", "[]")
        api.on("$base/lab-panels", "[]")
        api.on("$base/immunizations", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen { MedicalHistoryScreen(vm, testSession()) }

        compose.awaitText(
            "We can't tell you about this person's episodes yet — this didn't load. Nothing has been lost.",
        )
        absent("Add a condition or diagnosis")

        // The one retry re-reads BOTH halves, so a successfully-empty timeline may then offer
        // the first run it was right to withhold.
        api.on("$base/episodes", "[]")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Add a condition or diagnosis")
    }

    // --- Connections -------------------------------------------------------------------------

    /** The panel's next offer is proposing a link — over the links it merely could not read. */
    @Test fun connectionLinkReadFailureDoesNotReadAsNoPeopleLinked() {
        api.on(
            "units/$FAMILY_ID/connections",
            """[{"id":"conn-1","status":"accepted","direction":"outgoing","other_family_id":"fam-2","other_family_name":"Rivera household"}]""",
        )
        api.on("families/$FAMILY_ID/connections/conn-1/links", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession()) }

        compose.awaitText("Rivera household")
        compose.onNodeWithText("People and access").performScrollTo().performClick()

        compose.awaitText("The people linked on this connection could not be loaded.")
        absent("No people linked yet.")

        api.on("families/$FAMILY_ID/connections/conn-1/links", "[]")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("No people linked yet.")
    }
}
