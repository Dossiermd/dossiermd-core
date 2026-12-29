package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import com.dossiermd.ui.design.SCREEN_HEADER_TAG
import com.google.gson.JsonParser
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The owner's report: "the app does not let you log a medication or set new medication or
 * supplement records."
 *
 * This suite pins the ENTRY POINTS through the real shell rather than the form's own contract
 * (`RegimenActionReceiptTest` owns that): Regimen must offer exactly ONE visible
 * "Add medication", tapping it must reach a form, and completing that form must POST a
 * medication. The same for Supplements, and for the "+" sheet's Medication target.
 *
 * "Exactly one" is a product assertion, not test convenience: two controls with the same label
 * on one screen is the duplicate affordance the root CLAUDE.md forbids ("one concept, one
 * component, never duplicated"), and it is what made the previous build ambiguous.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenEntryPointsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)

    @Before
    fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/notifications", "[]")
            .on("$base/usage", """{"default_private":false}""")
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
            .withMedicationIntegrationFixture(day)
    }

    @After
    fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    private fun render(
        session: Session = testSession(),
        initialDestination: String? = null,
        widthDp: Int = 412,
        heightDp: Int = 900,
    ) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = widthDp, heightDp = heightDp) {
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

    private fun tab(label: String) =
        compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    /** The one node carrying [label]; fails loudly if a second one appears. */
    private fun onlyControl(label: String): SemanticsNodeInteraction {
        compose.onAllNodesWithText(label, substring = false).assertCountEquals(1)
        return compose.onNodeWithText(label, substring = false)
    }

    private fun creates() =
        api.requestBodies.filter { it.first == "POST" && it.second == "$base/supplements" }

    // The sheet names both the title and submit action "Add <kind>".
    private fun addButton(noun: String) =
        hasText("Add $noun", substring = false) and hasAnyAncestor(isDialog()) and
            SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button) and hasClickAction()

    private fun assertEmptyMedicationForm() {
        compose.onNode(
            hasText("Add medication", substring = false) and hasAnyAncestor(isDialog()) and hasClickAction().not(),
        ).assertExists()
        compose.onNode(addButton("medication")).assertIsNotEnabled()
    }

    /** Fill the shared regimen form's custom tab and save. */
    private fun saveCustomRegimen(noun: String, name: String) {
        compose.awaitText("Custom")
        compose.onNode(
            hasText("Custom", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.onNode(
            hasText("Name", substring = false) and
                SemanticsMatcher.keyIsDefined(SemanticsProperties.EditableText) and
                hasAnyAncestor(isDialog()),
        ).performTextInput(name)
        compose.toggleDoseNotKnown()
        compose.waitUntil(10_000) {
            compose.onAllNodes(addButton(noun) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(addButton(noun)).performClick()
    }

    @Test
    fun regimenCarriesOneAddMedicationThatCreatesAMedication() {
        api.onMethod(
            "$base/supplements",
            "POST",
            """{"id":"created","member_id":"mem-1","kind":"medication","active":true,"name":"Ramipril","frequency":"daily","target_per_day":1,"started_on":"2026-09-07"}""",
        )
        render(initialDestination = Dest.MedsHub.route)

        // The landing view is Today, at normal font, with medications already present.
        compose.awaitText("Lisinopril 10 mg")
        compose.onNodeWithText("Doses today", substring = false).assertExists()
        onlyControl("Add medication").assertIsDisplayed().performClick()

        saveCustomRegimen(noun = "medication", name = "Ramipril")
        compose.waitUntil(10_000) { creates().size == 1 }
        val body = JsonParser.parseString(creates().single().third).asJsonObject
        assertEquals("medication", body["kind"].asString)
        assertEquals("Ramipril", body["name"].asString)
        assertEquals("mem-1", body["member_id"].asString)
    }

    @Test
    fun medicationsPointsToTreatmentCycles() {
        api.on("$base/treatment-cycles", "[]")
        render(initialDestination = Dest.MedsHub.route)
        compose.awaitText(TREATMENT_CYCLES_POINTER)
        compose.onNodeWithText(TREATMENT_CYCLES_POINTER).performScrollTo().performClick()
        // The hub pill reads "Treatment cycles" on Medications too, so wait on the page's own action
        // and its read: the destination, for the person the Medications screen was showing.
        compose.awaitText("Add treatment")
        assertTrue(api.requests.any { it == "GET $base/treatment-cycles" })
        assertEquals("mem-1", ActivePerson.memberId)
        compose.onNodeWithText(TREATMENT_CYCLES_POINTER).assertDoesNotExist()
    }

    @Test
    fun medicationsHidesThePointerWhileTreatmentsIsOff() {
        render(
            session = testSession().copy(featureFlags = TEST_FEATURE_FLAGS - "treatments"),
            initialDestination = Dest.MedsHub.route,
        )
        compose.awaitText("Lisinopril 10 mg")
        compose.onNodeWithText(TREATMENT_CYCLES_POINTER).assertDoesNotExist()
    }

    @Test
    fun supplementsCarriesOneAddSupplementThatCreatesASupplement() {
        api.onMethod(
            "$base/supplements",
            "POST",
            """{"id":"created","member_id":"mem-1","kind":"supplement","active":true,"name":"Zinc","frequency":"daily","target_per_day":1,"started_on":"2026-09-07"}""",
        )
        render(initialDestination = Dest.Supplements.route)
        compose.awaitText("Vitamin D3 1000 IU")
        onlyControl("Add supplement").assertIsDisplayed().performClick()

        saveCustomRegimen(noun = "supplement", name = "Zinc")
        compose.waitUntil(10_000) { creates().size == 1 }
        val body = JsonParser.parseString(creates().single().third).asJsonObject
        assertEquals("supplement", body["kind"].asString)
        assertEquals("Zinc", body["name"].asString)
    }

    /** The Trends library's Regimen row, as a finger reaches it: the text AND the click. */
    private fun regimenRow() =
        compose.onNode(hasText("Regimen", substring = false) and hasClickAction())

    @Test
    fun theTrendsTabReachesRegimenAndItsOneAddControl() {
        render()
        tab("Track").performClick()
        compose.awaitText("Regimen")
        regimenRow().performScrollTo().performClick()
        // The library row opens the SELECTED person's regimen (Maya's), not the Everyone scope.
        compose.awaitText("Metformin 500 mg")
        onlyControl("Add medication").assertIsDisplayed()
        assertTrue(
            "Navigating to Regimen must not write: ${api.requests}",
            api.requests.none { it.startsWith("POST ") },
        )
    }

    @Test
    fun quickAddMedicationTargetOpensTheMedicationFormAndIsConsumedOnce() {
        render()
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("For Maya Ellison")
        // The sheet's own card — "Medication" alone also matches the medication rows behind it.
        compose.onNode(
            hasText("Medication", substring = false) and
                hasText("Prescribed or over the counter", substring = false),
        ).performScrollTo().performClick()

        compose.waitUntil(10_000) { PendingAdd.target == null }
        compose.awaitText("Custom")
        assertEmptyMedicationForm()
        assertNull("The quick-add intent must be consumed exactly once", PendingAdd.target)
        assertTrue(
            "Opening the form must not write: ${api.requests}",
            api.requests.none { it.startsWith("POST ") },
        )
    }

    @Test
    fun regimenHubLandsOnTheFirstEnabledChild() {
        // Pure: the landing rule itself — the Trends row's route (TrendsLibrary.kt `trackerRoute`).
        assertEquals("medications/mem-1", trackerRoute(TrendTracker.REGIMEN, "mem-1") { true })
        assertEquals("supplements/mem-1", trackerRoute(TrendTracker.REGIMEN, "mem-1") { it != "medications" })
        // With both kinds off there is no row to land from at all.
        assertEquals(false, TrendTracker.REGIMEN.enabled { false })

        // Through the shell: Supplements is the only child on. The Regimen entry must open it, not
        // the feature-off page for a route the entry is still shown for.
        val hidden = testSession().let {
            it.copy(me = it.me.copy(hidden_features = listOf("medications", "treatments")))
        }
        render(session = hidden)
        tab("Track").performClick()
        compose.awaitText("Supplements")
        compose.onNode(hasText("Supplements", substring = false) and hasClickAction())
            .performScrollTo().performClick()
        compose.awaitText("Vitamin D3 1000 IU")
        compose.onNodeWithText("This feature is hidden.", substring = false).assertDoesNotExist()
    }

    /**
     * The owner's report survived in ONE layout. A phone in landscape is 412 dp high, so the
     * screen drops its pinned footer — and the add had been left as an item inside the overflow
     * whose button reads "Log a dose". Nobody wanting to add a medication presses "Log a dose",
     * so the landing view of that layout offered no add affordance at all.
     *
     * It now carries a labelled add control of its own in the header, and the "Log a dose" menu
     * holds dose actions only.
     */
    @Test
    fun compactLandscapeCarriesOneVisibleAddOfItsOwn() {
        render(initialDestination = Dest.Medications.route, widthDp = 900, heightDp = 412)
        compose.awaitText("Lisinopril 10 mg")

        // No footer at this height, so nothing carries the words "Add medication" on the page…
        compose.onNodeWithText("Add medication", substring = false).assertDoesNotExist()
        // …and the one add is the header control, named for what it does.
        compose.onAllNodesWithContentDescription("Add medication").assertCountEquals(1)
        compose.onNodeWithContentDescription("Add medication").assertIsDisplayed().assertHasClickAction()

        // It is NOT also an item in the "Log a dose" menu — one control, one place.
        compose.onNodeWithText("Log a dose", substring = false).assertIsDisplayed().performClick()
        compose.awaitText("Log Metformin 500 mg")
        compose.onNodeWithText("Add medication", substring = false).assertDoesNotExist()
        // Leave the menu the way a user would, by the item it exists for.
        compose.onNodeWithText("All regimens", substring = false).performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Medication actions").fetchSemanticsNodes().isNotEmpty()
        }

        // The All view is a 340 dp list pane at this width, and a third control in that header
        // ellipsises the screen title — so there the add is the overflow's first item, under a
        // kebab that says it holds medication actions rather than that it logs a dose.
        compose.onNodeWithContentDescription("Add medication").assertDoesNotExist()
        compose.onNodeWithContentDescription("Medication actions").assertIsDisplayed().performClick()
        compose.onNodeWithText("Add medication", substring = false).assertIsDisplayed().performClick()

        // The real form opens, and opening it writes nothing.
        compose.awaitText("Custom")
        assertEmptyMedicationForm()
        assertTrue(
            "Opening the landscape add form must not write: ${api.requests}",
            api.requests.none { it.startsWith("POST ") },
        )
    }

    /** The header holds at most one row of controls — Regimen's is the
     *  Medications/Supplements hub pills. The Today/All mode control moved into the body above
     *  the list it switches, and the scope chip into the header's trailing slot (not a "row"). */
    @Test
    fun regimenHeaderHoldsOnlyTheHubPills() {
        render(initialDestination = Dest.MedsHub.route)
        compose.awaitText("Doses today")
        // The Today/All control is the first body element, so it composes
        // only once the regimen list itself has loaded.
        compose.awaitText("Lisinopril 10 mg")
        compose.onNode(hasText("Medications") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertExists()
        compose.onNode(hasText("Supplements") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertExists()
        compose.onNode(hasText("All regimens") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertDoesNotExist()
        compose.onNodeWithText("All regimens", substring = false).assertExists()
    }

    @Test
    fun viewerIsOfferedNoAddOnTheMedicationScreen() {
        render(session = testSession(role = "viewer"), initialDestination = Dest.Medications.route)
        compose.awaitText("Lisinopril 10 mg")
        compose.onNodeWithText("Add medication", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Medication actions").assertDoesNotExist()
        assertTrue(
            "A viewer session must issue no writes: ${api.requests}",
            api.requests.none { it.startsWith("POST ") },
        )
    }
}
