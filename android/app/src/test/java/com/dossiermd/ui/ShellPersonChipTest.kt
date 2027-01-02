package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Two shell rules, through the REAL shell rather than through an injected slot.
 *
 * **A tracker opened from Trends carries Back, and Back returns to the library.** The Track pill
 * row used to be the way between trackers; the library
 * replaced it, so the header holds at most a hub's own row of sub-views, and a person moves from
 * Regimen to Journal through Trends.
 *
 * **One person switcher, placed by the shell, on every person-scoped screen.** Half the tracker
 * screens once lost it to a trailing action of their own and every More screen went without, so
 * Screening (and Import, Integrations, Year in review, Medical history, Allergies, Immunisations,
 * Travel and the condition hubs) rendered one silent person with no way to change them.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ShellPersonChipTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var back: OnBackPressedDispatcher
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)

    /** Two people, of different sex and age, so a person-scoped screen's CONTENT differs. */
    private val roster = """[
      {"id":"mem-1","display_name":"Robert Ellison","is_self":true,"sex":"male","birth_date":"1962-05-04"},
      {"id":"mem-2","display_name":"Maya Ellison","sex":"female","birth_date":"1968-03-11"}]"""

    @Before
    fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", roster)
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/events", "[]")
            .on("$base/measurements", "[]")
            .on(
                "$base/measurements/daily",
                """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""",
            )
            .on("$base/metric-ranges", "[]")
            .on("$base/measurement-annotations", "[]")
            .on("$base/audit", "[]")
            .on("$base/sleep-entries", "[]")
            .on("$base/journal-entries", "[]")
    }

    @After
    fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    private fun render(session: Session = testSession(), initialDestination: String? = null) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(
                vm,
                AuthState.LoggedIn(session),
                foregroundServices = false,
                initialDestination = initialDestination,
                homeToday = { day },
            )
        }
        compose.waitForIdle()
    }

    private fun pill(label: String) =
        compose.onNode(hasText(label, substring = false) and isSelectable())

    private fun tab(label: String) =
        compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    private fun libraryRow(label: String) =
        compose.onNode(hasText(label, substring = false) and hasClickAction())

    private fun chip(name: String) =
        compose.onNodeWithContentDescription("Showing $name. Switch person")

    /** Exactly one switcher on the screen — two would be the duplicate affordance the
     *  canonical-component rule forbids. */
    private fun assertOneSwitcher() {
        compose.onAllNodes(hasContentDescription("Switch person", substring = true))
            .assertCountEquals(1)
    }

    // ---------------------------------------------------------------------------------------
    // From one tracker to another, through the library
    // ---------------------------------------------------------------------------------------

    @Test
    fun regimenReachesJournalBackThroughTheTrendsLibrary() {
        // The shared regimen fixture, with its own three-person roster — this test is about the
        // header and the way back, not about who the rows belong to.
        api.withMedicationIntegrationFixture(day)
        render(initialDestination = TRENDS_ROUTE)
        compose.awaitText("Everything tracked for")
        libraryRow("Regimen").performScrollTo().performClick()
        // The selected person's own regimen (Maya's, in this fixture).
        compose.awaitText("Metformin 500 mg")

        // The hub keeps its one row of sub-views; no row of sibling trackers sits above it.
        pill("Medications").assertIsSelected()
        pill("Supplements").assertIsNotSelected()
        pill("Journal").assertDoesNotExist()
        pill("Regimen").assertDoesNotExist()
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()

        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Everything tracked for")
        tab("Track").assertIsSelected()
        libraryRow("Journal").performScrollTo().performClick()
        compose.awaitText("How was Maya Ellison's day?")
        // Journal is a leaf, so it carries no row of sub-views at all.
        pill("Medications").assertDoesNotExist()
        tab("Track").assertIsSelected()
        assertTrue(
            "Moving between trackers must not write: ${api.requests}",
            api.requests.none { it.startsWith("POST ") },
        )
    }

    @Test
    fun sleepOpenedFromTrendsCarriesBackTheChipAndItsOwnControls() {
        // Three recent, distinct nights within the live screen's rolling 30-day window.
        val lastNight = todayDate().minusDays(1)
        api.on(
            "$base/sleep-entries",
            """[
              {"id":"n1","member_id":"mem-1","night_of":"${lastNight.minusDays(2)}","source":"manual","duration_basis":"reported","duration_min":410},
              {"id":"n2","member_id":"mem-1","night_of":"${lastNight.minusDays(1)}","source":"manual","duration_basis":"reported","duration_min":410},
              {"id":"n3","member_id":"mem-1","night_of":"$lastNight","source":"manual","duration_basis":"reported","duration_min":410}
            ]""",
        )
        render(initialDestination = TRENDS_ROUTE)
        compose.awaitText("Everything tracked for Robert")
        libraryRow("Sleep").performScrollTo().performClick()
        compose.awaitText("Averaging 6h 50m — 1h 10m under your 8h target")

        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
        chip("Robert Ellison").assertIsDisplayed()
        assertOneSwitcher()
        // The header itself carries no controls of its own any more — the
        // range lives on the overview card, and the primary action sits under it.
        compose.onNodeWithText("Summary window").assertDoesNotExist()
        compose.onNodeWithContentDescription("Time range, 30 days. Change").assertIsDisplayed()
        compose.onNodeWithText("Log sleep").assertIsEnabled()
    }

    // ---------------------------------------------------------------------------------------
    // The one person switcher
    // ---------------------------------------------------------------------------------------

    @Test
    fun trendsAndRecordsCarryTheChipAndTodayDoesNot() {
        render()
        // Today's rail is its switcher, so the shell gives it none.
        compose.awaitText("Robert")
        compose.onAllNodes(hasContentDescription("Switch person", substring = true)).assertCountEquals(0)

        tab("Track").performClick()
        compose.awaitText("Everything tracked for Robert")
        chip("Robert Ellison").assertIsDisplayed()
        assertOneSwitcher()

        tab("Records").performClick()
        compose.awaitText("Profile & emergency info")
        chip("Robert Ellison").assertIsDisplayed()
        assertOneSwitcher()
    }

    @Test
    fun screeningCarriesTheChipAndSwitchingItChangesTheRows() {
        render(initialDestination = Dest.Screening.route)
        // Robert, 64: a prostate conversation applies and a cervical smear does not.
        compose.awaitText("Prostate (PSA) discussion")
        assertOneSwitcher()
        chip("Robert Ellison").assertIsDisplayed().performClick()

        compose.onNodeWithText("Maya Ellison", substring = false).performClick()
        compose.waitUntil(10_000) { ActivePerson.memberId == "mem-2" }
        compose.awaitText("Cervical screening (smear test)")
        compose.onNodeWithText("Prostate (PSA) discussion", substring = false).assertDoesNotExist()
        chip("Maya Ellison").assertIsDisplayed()
        assertEquals("mem-2", ActivePerson.memberId)
        tab("Records").assertIsSelected()
        assertTrue(
            "Switching the person must not write: ${api.requests}",
            api.requests.none { it.startsWith("POST ") },
        )
    }

    @Test
    fun theChipMenuManagePeopleOpensPeople() {
        render(initialDestination = TRENDS_ROUTE)
        compose.awaitText("Everything tracked for Robert")
        chip("Robert Ellison").performClick()
        compose.onNodeWithText("Manage people…").performClick()
        compose.awaitText("Maya Ellison")
        compose.awaitText("Family tree")
        tab("More").assertIsSelected()
    }

    @Test
    fun theMeasurementsHeaderCarriesTheChip() {
        render(initialDestination = Dest.Measurements.route)
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasContentDescription("Switch person", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        chip("Robert Ellison").assertIsDisplayed()
        assertOneSwitcher()
    }

    @Test
    fun theSleepHeaderCarriesTheChip() {
        render(initialDestination = Dest.Sleep.route)
        compose.awaitText("No sleep logged yet")
        // The chip draws from the shell's own roster read, not Sleep's: the sleep read landing
        // first says nothing about it, so wait for the chip itself.
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasContentDescription("Switch person", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        chip("Robert Ellison").assertIsDisplayed()
        assertOneSwitcher()
    }

    @Test
    fun theAssessmentsHeaderCarriesTheChip() {
        api.on("$base/assessments", "[]").on("$base/questionnaires", "[]")
        render(initialDestination = Dest.Assessments.route)
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasContentDescription("Switch person", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        chip("Robert Ellison").assertIsDisplayed()
        assertOneSwitcher()
    }

    // ---------------------------------------------------------------------------------------
    // Genetics places its OWN chip — it must carry the shell's shared menu, not one
    // of its own.
    // ---------------------------------------------------------------------------------------

    @Test
    fun theGeneticsChipCarriesTheSharedMenu() {
        api.on("$base/genetic-variants", "[]")
        render(initialDestination = Dest.Genetics.route)
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasContentDescription("Switch person", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        chip("Robert Ellison").assertIsDisplayed()
        assertOneSwitcher()
        chip("Robert Ellison").performClick()
        compose.onNodeWithText("Manage people…").assertIsDisplayed()
        compose.onNodeWithText("Add a person").assertIsDisplayed()
    }

    @Test
    fun theGeneticsChipMenuOffersNoAddForAViewer() {
        api.on("$base/genetic-variants", "[]")
        render(session = testSession(role = "viewer"), initialDestination = Dest.Genetics.route)
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasContentDescription("Switch person", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        chip("Robert Ellison").performClick()
        compose.onNodeWithText("Manage people…").assertIsDisplayed()
        compose.onNodeWithText("Add a person").assertDoesNotExist()
    }

    // ---------------------------------------------------------------------------------------
    // Regimen also places its OWN chip — its scope carries "Everyone", which the
    // shell's roster cannot express. Four
    // `AppRoot` call sites thread the same two menu actions through as the shell's own chip and
    // Genetics'; a future edit that drops `onAddPerson` from one of them must fail here.
    // ---------------------------------------------------------------------------------------

    @Test
    fun theMedicationsChipCarriesTheSharedMenu() {
        api.withMedicationIntegrationFixture(day)
        render(initialDestination = Dest.Medications.route)
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasContentDescription("Switch person", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        // Medications' own scope defaults to "Everyone" (includeEveryone = true), not the
        // signed-in person — unlike every other person-scoped screen's chip.
        chip("Everyone").assertIsDisplayed()
        assertOneSwitcher()
        chip("Everyone").performClick()
        compose.onNodeWithText("Manage people…").assertIsDisplayed()
        compose.onNodeWithText("Add a person").assertIsDisplayed()
    }

    /** "Everyone" is no second person: one person leaves nobody to switch to, here as elsewhere. */
    @Test
    fun aFamilyOfOneHasNoChipOnAnyRegimenTab() {
        api.withMedicationIntegrationFixture(day)
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/treatment-cycles", "[]")
        render(initialDestination = Dest.Medications.route)
        compose.awaitText("Metformin 500 mg")
        fun assertNoSwitcher() {
            compose.settleFakeApi()
            compose.onAllNodes(hasContentDescription("Switch person", substring = true)).assertCountEquals(0)
        }
        assertNoSwitcher()
        pill("Supplements").performClick()
        compose.awaitText("Vitamin D3 1000 IU")
        assertNoSwitcher()
        pill("Treatment cycles").performClick()
        compose.awaitText("No treatments tracked")
        assertNoSwitcher()
    }

    /** With no switcher to pick them, the one person is the page's person: their private item shows. */
    @Test
    fun theOnlyPersonsPrivateMedicationShowsWithNoSwitcher() {
        api.withMedicationIntegrationFixture(day)
            .on("$base/members", """[{"id":"mem-2","display_name":"Maya Ellison"}]""")
        render(initialDestination = Dest.Medications.route)
        compose.awaitText("Private regimen")
        compose.onAllNodes(hasContentDescription("Switch person", substring = true)).assertCountEquals(0)
    }

    @Test
    fun theMedicationsChipMenuOffersNoAddForAViewer() {
        api.withMedicationIntegrationFixture(day)
        render(session = testSession(role = "viewer"), initialDestination = Dest.Medications.route)
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasContentDescription("Switch person", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        chip("Everyone").performClick()
        compose.onNodeWithText("Manage people…").assertIsDisplayed()
        compose.onNodeWithText("Add a person").assertDoesNotExist()
    }
}
