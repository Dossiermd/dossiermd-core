package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.DossierMDTheme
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
import org.robolectric.shadows.ShadowToast

/**
 * The five front doors, driven through the real `MainShell`.
 *
 * Every one of these screens was registered, rendered correctly and unreachable. `Dest.Search`
 * had no `navigate` caller anywhere in `ui/`; the bare `assistant` route was opened only by a
 * person page's pre-filled deep link; `caregiver` was opened only by an adherence notification;
 * and `me` was the *start* destination for a returning account and nothing else, so the personal
 * briefing was gone for the session after the first tab tap while the bar highlighted More —
 * which, at the time, did not list it either. (Me's door is More › System now, and People's is
 * More › Household and the person chip's "Manage people…": neither is a tab any more.)
 *
 * So this test asks only what a finger can ask: it starts the shell, taps the visible control, and
 * reads the title of the screen that comes up. Ownership tests (`ShellNavigationTest`) stayed green
 * through all of it, which is why they are not enough on their own.

 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ShellEntryPointsTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private lateinit var back: OnBackPressedDispatcher
    private val base = "families/$FAMILY_ID"
    private val today = java.time.LocalDate.of(2026, 9, 7)

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        // Permissive: this is about which doors exist, not about what is behind them. Every
        // read Today and People make is still fixtured, so nothing renders a failure card that
        // could hide a missing control (gotcha 20).
        api = FakeApi()
            .on("$base/members", MEMBERS)
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/events", "[]")
            .on("$base/measurements", "[]")
            .on(
                "$base/measurements/daily",
                """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""",
            )
            .on("$base/supplements", "[]")
            .on("$base/sleep-entries", "[]")
            .on("$base/records", "[]")
            .on("$base/documents", "[]")
            .on("$base/caregiver/overview", CAREGIVER)
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        ShadowToast.reset()
    }

    private fun render(session: Session = testSession(), width: Int = 412) {
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(widthDp = width, heightDp = 900) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            DossierMDTheme {
                MainShell(
                    vm,
                    AuthState.LoggedIn(session),
                    foregroundServices = false,
                    homeToday = { today },
                )
            }
        }
        // The household rail's own first name: the roster has landed and Today has drawn.
        compose.awaitText("Robert")
    }

    private fun tab(label: String) =
        compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    /** Today's own title — the bar's "Today" label is the selectable one. */
    private fun todayTitle() = compose.onNode(hasText("Today", substring = false) and !isSelectable())

    /** People left the bar: its front door is More › Household. */
    private fun openPeople() {
        tab("More").performClick()
        compose.awaitText("HOUSEHOLD")
        compose.onNode(hasText("People", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Maya Ellison")
    }

    /** Me's front door is More › System (the briefing row left Today). */
    private fun openMeFromMore() {
        tab("More").performClick()
        compose.awaitText("HOUSEHOLD")
        compose.onNode(hasText("Me", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Next appt.")
    }

    // ---------------------------------------------------------------------------------------
    // Me — Today's self view
    // ---------------------------------------------------------------------------------------

    /**
     * The app opens on Today. A returning account used to open on Me, and since nothing navigated
     * to Me the briefing could never be reopened — the start destination was the *reason* it was
     * unreachable, not a mitigation for it.
     */
    @Test fun aReturningUserLandsOnTodayWithTheTodayTabSelected() {
        render()
        todayTitle().assertExists()
        tab("Today").assertIsSelected()
        compose.onNodeWithText("Your briefing", substring = false).assertDoesNotExist()
        assertTrue("Opening the app must not write", api.requests.all { it.startsWith("GET ") })
    }

    /**
     * The door itself: a labelled row under More › System that opens the briefing, and Today is
     * the selected tab while it is showing (Me is Today's self view). Then leave it and come back
     * through the same control — the journey the audit says nobody could complete.
     */
    @Test fun moreOpensMeAndTodayRemainsTheSelectedTab() {
        render()
        openMeFromMore()
        tab("Today").assertIsSelected()

        // Leave, and come back the same way.
        tab("Track").performClick()
        compose.awaitText("Everything tracked for")
        openMeFromMore()
        tab("Today").assertIsSelected()
    }

    /** Back from Me returns to Today rather than leaving the app or landing in More. */
    @Test fun backFromTheBriefingReturnsToToday() {
        render()
        openMeFromMore()
        compose.runOnIdle { back.onBackPressed() }
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Next appt.").fetchSemanticsNodes().isEmpty() }
        todayTitle().assertExists()
        tab("Today").assertIsSelected()
    }

    // ---------------------------------------------------------------------------------------
    // Search
    // ---------------------------------------------------------------------------------------

    /** Today's header reaches Search, and a result opens the thing it names. */
    @Test fun theTodaySearchActionReachesSearchAndAResultOpensItsRecord() {
        api.on(
            "$base/search",
            """{"query":"hba1c","truncated":false,"hits":[
              {"id":"doc-1","kind":"document","title":"Endocrinology letter","subtitle":"Robert · 12 Aug 2026","member_id":"mem-1"}
            ]}""",
        )
        api.on("$base/documents/doc-1", DOCUMENT)
        api.on("$base/documents/doc-1/share-links", "[]")
        api.on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
        render()
        compose.onNodeWithContentDescription("Search").performClick()
        compose.awaitText("Search or jump to…")
        compose.onNodeWithText("Search or jump to…", substring = false).performTextInput("hba1c")
        compose.awaitText("Endocrinology letter")
        // The kind leads the row as a tag, which is the provenance frame v3-15 is about.
        compose.onNodeWithText("Document", substring = false).assertExists()
        compose.onNodeWithText("Endocrinology letter", substring = false).performClick()
        // The record the hit named, not merely "something changed": the detail screen asks the
        // server for that one document, and the palette is gone.
        compose.waitUntil(20_000) { api.requests.any { it == "GET $base/documents/doc-1" } }
        compose.onNodeWithText("Search or jump to…", substring = false).assertDoesNotExist()
    }

    /** People's header reaches Search too. */
    @Test fun thePeopleHeaderReachesSearch() {
        render()
        openPeople()
        compose.onNodeWithContentDescription("Search").performClick()
        compose.awaitText("Search or jump to…")
    }

    // ---------------------------------------------------------------------------------------
    // Assistant
    // ---------------------------------------------------------------------------------------

    /** The bare assistant route, from Today's header — no person page, no pre-filled prompt. */
    @Test fun theTodayAssistantActionOpensTheAssistant() {
        api.on("$base/assistant/threads", "[]")
        render()
        compose.onNodeWithContentDescription("Ask the assistant").performClick()
        compose.awaitText("Answers come only from your records")
    }

    /** With the assistant switched off there is no action to press. */
    @Test fun theAssistantActionIsAbsentWhenTheFeatureIsOff() {
        render(session = testSession().copy(featureFlags = mapOf("assistant" to false)))
        compose.onNodeWithContentDescription("Ask the assistant").assertDoesNotExist()
        compose.onNodeWithContentDescription("Search").assertExists()
    }

    // ---------------------------------------------------------------------------------------
    // Caregiver — People's household view
    // ---------------------------------------------------------------------------------------

    @Test fun peopleOffersTheCaregiverOverviewAndMoreOwnsIt() {
        render()
        openPeople()
        compose.onNodeWithText("Overview", substring = false).performClick()
        compose.awaitText("2 of 4 items behind; all assessed")
        compose.onNodeWithText("Caregiver overview", substring = false).assertExists()
        // The household's screens belong to More › Household now that People left the bar.
        tab("More").assertIsSelected()
    }

    @Test fun theCaregiverOverviewIsAbsentWithTheFlagOff() {
        render(session = testSession().copy(featureFlags = mapOf("caregiver" to false)))
        openPeople()
        compose.onNodeWithText("Overview", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Family tree", substring = false).assertExists()
    }

    /** A number that names a screen opens it, for the person whose number it is. */
    @Test fun aCaregiverAppointmentTileOpensThatPersonsCalendar() {
        render()
        openPeople()
        compose.onNodeWithText("Overview", substring = false).performClick()
        // Wait on the overview's DATA, not its title: the title is chrome and is on screen
        // before a byte of the aggregation has landed.
        compose.awaitText("2 of 4 items behind; all assessed")
        // The tile says in full what it opens and for whom; "Overdue / 2 / appointments" is three
        // fragments to a screen reader and names no destination.
        compose.onNodeWithContentDescription(
            "open overdue appointments for Maya Ellison",
            substring = true,
        ).performScrollTo().performClick()
        compose.awaitText("Calendar options")
        assertEquals("mem-2", ActivePerson.memberId)
    }

    // ---------------------------------------------------------------------------------------
    // People — adding the next person
    // ---------------------------------------------------------------------------------------

    /**
     * A populated household had no first-level way to add the next person: the "Add a person"
     * button existed only in the EMPTY directory and in the family tree's own footer.
     */
    @Test fun aPopulatedDirectoryOffersAddAPersonToAnEditor() {
        render()
        openPeople()
        compose.onNodeWithText("Add a person", substring = false).assertIsDisplayed().performClick()
        compose.awaitText("Family tree")
        // The intent reaches the tree's own add editor and is consumed exactly once.
        compose.waitUntil(20_000) { PendingAdd.target == null }
        // "Add person" is the editor's own confirm button — the tree's footer reads "Add a person".
        compose.awaitText("Add person")
    }

    @Test fun aViewerIsOfferedNoWayToAddAPerson() {
        render(session = testSession(role = "viewer"))
        openPeople()
        compose.onNodeWithText("Add a person", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Family tree", substring = false).assertExists()
        assertTrue("A read-only session writes nothing", api.requests.all { it.startsWith("GET ") })
    }

    private companion object {
        val MEMBERS = """
            [{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},
             {"id":"mem-2","display_name":"Maya Ellison"}]
        """.trimIndent()

        /** Maya first: "needs attention" sorts to the top, and her tiles are the ones tapped. */
        val CAREGIVER = """
            {"generated_on":"2026-09-07","members":[
              {"member_id":"mem-2","member_name":"Maya Ellison","overdue_reminders":2,"upcoming_events":3,
               "abnormal_labs_recent":1,"critical_labs_recent":0,"supplements_tracked":4,
               "supplements_assessed":4,"supplements_unassessed":0,"supplements_behind":2,"supplement_adherence":0.5},
              {"member_id":"mem-1","member_name":"Robert Ellison","is_self":true,"overdue_reminders":0,
               "upcoming_events":1,"abnormal_labs_recent":0,"critical_labs_recent":0,
               "supplements_tracked":2,"supplements_assessed":2,"supplements_unassessed":0,"supplements_behind":0,"supplement_adherence":0.95}
            ]}
        """.trimIndent()

        val DOCUMENT = """
            {"id":"doc-1","member_id":"mem-1","filename":"Endocrinology letter.pdf",
             "content_type":"application/pdf","document_type":"letter","document_date":"2026-08-12",
             "size_bytes":1024,"linked_record_ids":[],"tags":[],"exclude_from_processing":false}
        """.trimIndent()
    }
}
