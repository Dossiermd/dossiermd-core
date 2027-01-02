package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.LocalActivity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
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
 * The Records screens' ACTIONS, through the real screens with populated fixtures.
 *
 * Every screen in this domain is reachable again once the More whitelist lands, and the audit's
 * through-line was that most of them had lost the action that makes them useful: a medical-history
 * record could be read but never edited, a recorded immunisation dose deleted itself on one tap,
 * Screening's "Schedule" lived in a second copy of the same list, and Insurance's only "Add policy"
 * sat inside a disclosure that is closed by default. Each test here is one of those actions.
 *
 * Strict [FakeApi], populated fixtures, wait on data rather than chrome, and audit the
 * unmatched requests at teardown so a screen that quietly reads something new fails loudly.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RecordsScreenActionsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before
    fun setup() {
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi()
    }

    @After
    fun teardown() {
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
            ActivePerson.memberId = null
            PendingAdd.target = null
            PendingNav.route = null
            OfflineState.markOnline()
        }
    }

    private val members =
        """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"sex":"male","birth_date":"1963-04-02"}]"""

    private val asthma = RecordOut(
        id = "rec-1",
        member_id = "mem-1",
        record_type = "condition",
        occurred_on = "2019-03-14",
        title = "Asthma",
        body = "Reviewed annually",
        details = mapOf("status" to "managed"),
    )

    /** The read set `MedicalHistoryScreen` makes for one person. */
    private fun medicalHistoryFixture(records: String = Gson().toJson(listOf(asthma))): FakeApi =
        api.strict()
            .on("$base/members", members)
            .on("$base/usage", """{"preferred_taxonomy":"none","default_private":false}""")
            .on("$base/records", records)
            .on("$base/members/mem-1/hubs", """[{"id":"hub-asthma","member_id":"mem-1","record_id":"rec-1","title":"Asthma tracking","tile_count":4}]""")
            .on("$base/records/rec-1/document-links", """{"documents":[],"collections":[]}""")
            .on("$base/events", "[]")
            .on("$base/lab-panels", "[]")
            .on("$base/immunizations", "[]")
            .on("$base/episodes", "[]")
            .on("$base/condition-catalog", """{"concepts":[]}""")

    // -----------------------------------------------------------------------------------
    // Medical history — edit / delete / open hub, and a pinned add
    // -----------------------------------------------------------------------------------

    @Test
    fun aConditionDetailOffersEditAndSavingItRefreshesTheList() {
        medicalHistoryFixture()
        api.onMethod(
            "$base/records/rec-1",
            "PATCH",
            Gson().toJson(asthma.copy(title = "Asthma (well controlled)")),
        )
        val vm = testViewModel(api.repository())
        compose.renderScreen { MedicalHistoryScreen(vm, testSession()) }
        compose.awaitText("Asthma")

        // The row opens a PUSHED detail, not a modal with a single "Close".
        compose.onAllNodesWithText("Asthma", substring = false).onFirst().performClick()
        compose.onNodeWithText("Close", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Edit").assertIsDisplayed().performClick()

        compose.awaitText("Edit record")
        val title = compose.onNode(hasText("Condition") and hasSetTextAction() and hasAnyAncestor(isDialog()))
        title.performTextClearance()
        title.performTextInput("Asthma (well controlled)")
        // The edited record is what the list reloads with.
        api.on("$base/records", Gson().toJson(listOf(asthma.copy(title = "Asthma (well controlled)"))))
        compose.onNode(
            hasText("Save", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
        ).performClick()

        // The form holds the same words until the save lands, so wait for it to close.
        compose.waitUntilShowing(20_000) { compose.countOf("Edit record") == 0 }
        compose.awaitText("Asthma (well controlled)")
        val patches = api.requestBodies.filter { it.first == "PATCH" && it.second == "$base/records/rec-1" }
        assertEquals(1, patches.size)
        assertTrue(patches.single().third.contains("Asthma (well controlled)"))
    }

    @Test
    fun aConditionCanBeDeletedFromItsDetailAndDisappearsFromTheList() {
        medicalHistoryFixture()
        api.onMethod("$base/records/rec-1", "DELETE", "", statusCode = 204)
        val vm = testViewModel(api.repository())
        compose.renderScreen { MedicalHistoryScreen(vm, testSession()) }
        compose.awaitText("Asthma")

        compose.onAllNodesWithText("Asthma", substring = false).onFirst().performClick()
        compose.onNodeWithContentDescription("Edit").performClick()
        compose.awaitText("Edit record")

        // Delete is behind a confirmation; one tap arms it and sends nothing.
        compose.onNode(
            hasText("Delete", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
        ).performClick()
        assertTrue(api.requests.none { it.startsWith("DELETE ") })

        api.on("$base/records", "[]")
        compose.onNodeWithText("Tap again to delete", substring = false).performClick()

        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("Asthma", substring = false).fetchSemanticsNodes().isEmpty()
        }
        assertEquals(
            listOf("DELETE $base/records/rec-1"),
            api.requests.filter { it.startsWith("DELETE ") },
        )
    }

    @Test
    fun aConditionWithAHubLinksToItsPageFromTheListAndFromItsDetail() {
        medicalHistoryFixture()
        var openedHub: String? = null
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MedicalHistoryScreen(vm, testSession(), onOpenConditionHub = { openedHub = it })
        }
        compose.awaitText("Asthma")

        compose.awaitText("Open Asthma tracking page")
        compose.onNodeWithText("Open Asthma tracking page", substring = false).performClick()
        assertEquals("hub-asthma", openedHub)
        openedHub = null

        compose.onAllNodesWithText("Asthma", substring = false).onFirst().performClick()
        compose.awaitText("Everything tracked for this condition")
        compose.onNodeWithText("Asthma tracking page", substring = false).performScrollTo().performClick()
        assertEquals("hub-asthma", openedHub)
    }

    @Test
    fun backLeavesTheConditionDetailAndReturnsToTheHistory() {
        medicalHistoryFixture()
        lateinit var activity: ComponentActivity
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            activity = LocalActivity.current as ComponentActivity
            MedicalHistoryScreen(vm, testSession())
        }
        compose.awaitText("Asthma")

        compose.onAllNodesWithText("Asthma", substring = false).onFirst().performClick()
        awaitHeading("Asthma")
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        awaitHeading("Medical history")
    }

    private fun awaitHeading(text: String) = compose.waitUntilShowing(10_000) {
        compose.onAllNodes(hasText(text, substring = false) and androidx.compose.ui.test.SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.Heading)).fetchSemanticsNodes().isNotEmpty()
    }

    // -----------------------------------------------------------------------------------
    // Immunisations — back returns to the summary, and delete asks first
    // -----------------------------------------------------------------------------------

    private fun immunisationsFixture(): FakeApi =
        api.strict()
            .on("$base/members", members)
            .on(
                "$base/immunizations",
                """[{"id":"dose-1","member_id":"mem-1","vaccine_code":"influenza","dose_number":1,"given_on":"2025-11-02","provider":"Northgate Surgery"}]""",
            )

    @Test
    fun backClosesTheDoseEditorAndKeepsTheSummaryOnScreen() {
        immunisationsFixture()
        lateinit var activity: ComponentActivity
        compose.renderScreen {
            activity = LocalActivity.current as ComponentActivity
            ImmunizationsScreen(
                api.repository(),
                testSession(),
                preselectMemberId = "mem-1",
                currentDay = java.time.LocalDate.of(2026, 9, 7),
            )
        }
        compose.awaitText("Schedule details & record a dose")

        compose.onNodeWithText("Schedule details & record a dose").performClick()
        compose.awaitText("Hide dose details")

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Hide dose details", substring = false).assertDoesNotExist()
    }

    @Test
    fun deletingARecordedDoseAsksFirstAndOnlyThenWrites() {
        immunisationsFixture()
        api.onMethod("$base/immunizations/dose-1", "DELETE", "", statusCode = 204)
        compose.renderScreen {
            ImmunizationsScreen(
                api.repository(),
                testSession(),
                preselectMemberId = "mem-1",
                currentDay = java.time.LocalDate.of(2026, 9, 7),
            )
        }
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        compose.awaitText("Hide dose details")

        // Scroll by the icon, not the vaccine name: the name also appears in the full schedule,
        // and performScrollToNode needs a unique match.
        compose.onNode(hasScrollToIndexAction())
            .performScrollToNode(hasContentDescription("Delete Influenza (flu) dose"))
        compose.onNodeWithContentDescription("Delete Influenza (flu) dose").performClick()

        // The confirmation is the one ConfirmDialog, and nothing has been written yet.
        compose.awaitText("Delete this dose?")
        assertTrue(api.requests.none { it.startsWith("DELETE ") })

        api.on("$base/immunizations", "[]")
        compose.onNode(
            hasText("Delete", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
        ).performClick()

        compose.waitUntil(20_000) { api.requests.any { it.startsWith("DELETE ") } }
        assertEquals(
            listOf("DELETE $base/immunizations/dose-1"),
            api.requests.filter { it.startsWith("DELETE ") },
        )
    }

    // -----------------------------------------------------------------------------------
    // Screening — V77-02 (a row opens a detail carrying Schedule; no duplicate list)
    // -----------------------------------------------------------------------------------

    @Test
    fun aScreeningRowOpensADetailThatCarriesSchedule() {
        api.strict()
            .on("$base/members", members)
            .on("$base/events", "[]")
            .on("$base/members/mem-1/hereditary-risk", "[]")
        compose.renderScreen {
            ScreeningScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Bowel cancer screening")

        // The row is not a disclosure toggle in disguise: the second list is gone entirely.
        compose.onNodeWithText("Suggested for Robert Ellison", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Schedule", substring = false).assertDoesNotExist()

        compose.onNodeWithText("Bowel cancer screening", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().assertIsDisplayed()
    }

    @Test
    fun screeningForSomeoneWhoHasDiedShowsWhatWasDoneAndPlansNothing() {
        api.strict()
            .on("$base/members", members.replace("\"birth_date\"", "\"is_deceased\":true,\"deceased_on\":\"2024-05-01\",\"birth_date\""))
            .onQuery(
                "$base/events", mapOf("start" to "1900-01-01"),
                """[{"id":"ev-1","member_id":"mem-1","event_type":"screening","title":"Bowel cancer screening","screening_key":"bowel_screening","scheduled_for":"2020-03-01","completed_on":"2020-03-02","status":"completed"}]""",
            )
            // A plan would be withheld without family history; past results don't need it.
            .on("$base/members/mem-1/hereditary-risk", "{}", 503)
        compose.renderScreen {
            ScreeningScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Robert Ellison has died.")
        compose.onNodeWithText("Bowel cancer screening", substring = false).assertExists()
        compose.onNodeWithText("Done · last done", substring = true).assertExists()
        for (absent in listOf("next suggested", "Schedule", "Dental check-up", "Not currently suggested", "Details & scheduling")) {
            compose.onNodeWithText(absent, substring = true).assertDoesNotExist()
        }
    }

    // -----------------------------------------------------------------------------------
    // Insurance — the empty state offers Add policy without opening a disclosure
    // -----------------------------------------------------------------------------------

    @Test
    fun theEmptyInsuranceStateOffersAddPolicyAndOpensTheEditor() {
        api.strict()
            .on("$base/members", members)
            .on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", "[]")
            .on("$base/medical-expenses", "[]")
        compose.renderScreen { InsuranceScreen(api.repository(), testSession()) }
        compose.awaitText("Nothing tracked yet")

        // Exactly one "Add policy" — the pinned footer — and it opens the editor with the
        // "Manage policies" disclosure still closed.
        compose.onNodeWithText("Add policy", substring = false).assertIsDisplayed().performClick()
        compose.awaitText("Insurer")
        compose.onNode(isDialog()).assertExists()
    }

    @Test
    fun aViewerIsOfferedNoInsuranceAdd() {
        api.strict()
            .on("$base/members", members)
            .on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", "[]")
            .on("$base/medical-expenses", "[]")
        compose.renderScreen { InsuranceScreen(api.repository(), testSession(role = "viewer")) }
        compose.awaitText("Nothing tracked yet")
        compose.onNodeWithText("Add policy", substring = false).assertDoesNotExist()
    }

    // -----------------------------------------------------------------------------------
    // Documents — the upload sheet offers the folder / scan-series route
    // -----------------------------------------------------------------------------------

    @Test
    fun theUploadSheetOffersTheFolderOrScanSeriesRoute() {
        api.strict()
            .on("$base/members", members)
            .on("$base/documents", "[]")
            .on("$base/collections", "[]")
            .on("$base/records", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            DocumentsScreen(vm, testSession(), onOpenCollection = {}, onOpenExtract = {})
        }
        compose.awaitText("Scan a document")

        compose.onNodeWithText("Scan a document", substring = false).performScrollTo().performClick()
        compose.awaitText("Add a document")
        compose.onNodeWithText("Folder or scan series", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Several files as one collection, or a DICOM study", substring = false)
            .assertIsDisplayed()
    }

    // -----------------------------------------------------------------------------------
    // Captures — the two frames the audit could not judge, at a real 412x900 device
    // -----------------------------------------------------------------------------------

    @Test
    fun careTeamCapturesItsWholeFrameWithThePinnedAdd() {
        api.strict()
            .on("$base/members", members)
            .on(
                "$base/care-providers",
                """[
                  {"id":"cp-1","member_id":"mem-1","name":"Dr Amara Okafor","specialty":"General practice","phone":"01865 555 210","address":"Northgate Surgery, Oxford"},
                  {"id":"cp-2","member_id":"mem-1","name":"Dr Priya Basran","specialty":"Endocrinology","phone":"020 7946 0812","address":"St Thomas' Hospital, London"},
                  {"id":"cp-3","name":"Northgate Pharmacy","phone":"01865 555 990"}
                ]""",
            )
            .on("$base/records", "[]")
        compose.renderScreen(theme = ThemeMode.LIGHT) {
            CareTeamScreen(api.repository(), testSession())
        }
        compose.awaitText("Dr Amara Okafor")
        compose.waitForIdle()
        compose.capture("screen-care-team")

        compose.shows("Dr Amara Okafor")
        compose.shows("Endocrinology")
        compose.onNodeWithText("Add provider", substring = false).assertIsDisplayed()
    }

    @Test
    fun immunisationsCapturesItsWholeFrameAtDeviceSize() {
        immunisationsFixture()
        compose.renderScreen(theme = ThemeMode.LIGHT) {
            ImmunizationsScreen(
                api.repository(),
                testSession(),
                preselectMemberId = "mem-1",
                currentDay = java.time.LocalDate.of(2026, 9, 7),
            )
        }
        compose.awaitText("Schedule details & record a dose")
        compose.waitForIdle()
        compose.capture("screen-immunisations")

        compose.shows("Immunisations")
        compose.shows("No record")
    }
}
