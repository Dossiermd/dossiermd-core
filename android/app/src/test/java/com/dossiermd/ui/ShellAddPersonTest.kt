package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import com.dossiermd.data.UsageOut
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The household's front door now that People left the bar, through the REAL shell: both the
 * enabled and the read-only path of every gated "Add a person" (android/CLAUDE.md, "Architecture: the shell").
 * Each enabled path follows the tap to the family tree's own add form — a row that merely navigates would pass
 * a "the label is tappable" check while opening nothing.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ShellAddPersonTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var back: OnBackPressedDispatcher
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)
    private val solo = UsageOut(members_used = 1, member_seats = 1)
    private val household = """[
      {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
      {"id":"mem-2","display_name":"Maya Ellison"}]"""

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", household)
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/records", "[]")
            .on("$base/family-history", """{"entries":[]}""")
            .on(
                "$base/tree",
                """{"root_member_id":"mem-1","nodes":[
                  {"id":"mem-1","display_name":"Robert Ellison","is_self":true,"degree":0,"generation":0},
                  {"id":"mem-2","display_name":"Maya Ellison","degree":1,"generation":0}],"edges":[]}""",
            )
            .on(
                "$base/tree/connected",
                """{"root_logical_id":"mem-1","units":[{"family_id":"$FAMILY_ID","name":"Ellison household"}],"nodes":[],"edges":[]}""",
            )
            .on(
                "$base/measurements/daily",
                """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""",
            )
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    private fun render(session: Session, initialDestination: String) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(
                vm, AuthState.LoggedIn(session), foregroundServices = false,
                initialDestination = initialDestination, homeToday = { day },
            )
        }
        compose.waitForIdle()
    }

    private fun onlyRobert() = api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")

    private fun tab(label: String) = compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    /** The tree's add form — matched inside its own surface, never the More row of the same name. */
    private fun awaitTreeAddForm() {
        compose.waitUntil(20_000) { compose.onAllNodesWithTag("editor-surface").fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasText("Add a person", substring = false) and hasAnyAncestor(hasTestTag("editor-surface")))
            .assertExists()
        assertNull("The tree did not consume the add intent", PendingAdd.target)
    }

    @Test fun soloEditorAddsAPersonFromMoreAndBackReturnsToMore() {
        onlyRobert()
        render(testSession(usage = solo), MORE_ROUTE)
        compose.awaitText("HOUSEHOLD")
        // Keeps My profile/access for solo users. Adding still uses the canonical tree form.
        compose.onNode(hasText("My profile", substring = false) and hasClickAction()).assertIsDisplayed()
        compose.onNode(hasText("Caregiver", substring = false) and hasClickAction()).assertDoesNotExist()
        compose.onNode(hasText("Family tree", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Fit to screen")
        compose.onNode(hasText("Add a person", substring = false) and hasClickAction()).performClick()
        awaitTreeAddForm()
        tab("More").assertIsSelected()

        // Close the form, then leave the tree: the add flow is More's own, so Back lands on More.
        compose.onNode(hasText("Cancel", substring = false) and hasAnyAncestor(hasTestTag("editor-surface"))).performClick()
        compose.waitUntil(20_000) { compose.onAllNodesWithTag("editor-surface").fetchSemanticsNodes().isEmpty() }
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("HOUSEHOLD")
        compose.onNode(hasText("My profile", substring = false) and hasClickAction()).assertIsDisplayed()
        org.junit.Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun soloViewerKeepsProfileAndTreeWithoutAnAddAction() {
        onlyRobert()
        render(testSession(role = "viewer", usage = solo), MORE_ROUTE)
        compose.awaitText("HOUSEHOLD")
        compose.onNode(hasText("My profile", substring = false) and hasClickAction()).assertIsDisplayed()
        compose.onNodeWithText("Add a person").assertDoesNotExist()
        compose.onNode(hasText("Family tree", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Fit to screen")
        compose.onNodeWithText("Add a person").assertDoesNotExist()
        org.junit.Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun householdEditorAddsAPersonFromTheChipMenu() {
        render(testSession(), TRENDS_ROUTE)
        compose.waitUntil(20_000) {
            compose.onAllNodesWithContentDescription("Showing Robert Ellison. Switch person").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Showing Robert Ellison. Switch person").performClick()
        compose.onNodeWithText("Add a person").performClick()
        awaitTreeAddForm()
        tab("More").assertIsSelected()
    }

    /** The People row carries the same line the People screen heads itself with. */
    @Test fun thePeopleRowSummarisesTheHousehold() {
        api.on(
            "$base/notifications",
            """[{"id":"n-1","kind":"reminder","title":"BP check","member_id":"mem-2","read":false,"created_at":"2026-09-07T08:00:00Z"}]""",
        )
        render(testSession(), MORE_ROUTE)
        compose.awaitText("2 tracked · 1 need attention")
    }
}
