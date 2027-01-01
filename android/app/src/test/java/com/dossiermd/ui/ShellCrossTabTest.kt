package com.dossiermd.ui

import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Moving between tabs through the REAL shell, where a tab's saved stack can come back with it.
 *
 * **A cross-tab open carries its own arguments.** Records' "Current medicines" opens a Trends tracker for the
 * selected person. Switching tabs restores the stack a tab was left on, and a restored entry keeps the
 * arguments it was saved with — so re-opening medicines for a second person used to bring back the FIRST
 * person's list, and reset the selected person to them.
 *
 * **A pushed screen in any tab has the header Back**, and Back returns to where it was opened from.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ShellCrossTabTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        // Roster: mem-1 Maya (self, takes Metformin), mem-2 Robert (takes Lisinopril).
        api = FakeApi()
            .withMedicationIntegrationFixture(day)
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/records", "[]")
            .on("$base/lab-panels", "[]")
            .on("$base/documents", "[]")
            .on("$base/events", "[]")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.clear()
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    private fun render(session: Session = testSession(), initialDestination: String? = null) {
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            val state = vm.auth as? AuthState.LoggedIn
            if (state != null) MainShell(
                vm, state, foregroundServices = false,
                initialDestination = initialDestination, homeToday = { day },
            )
        }
        compose.waitForIdle()
    }

    private fun tab(label: String) = compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    @Test fun recordsOpensTheSelectedPersonsMedicinesAfterASwitch() {
        render()
        tab("Records").performClick()
        compose.awaitText("Current medicines")
        compose.onNode(hasText("Current medicines") and hasClickAction()).performClick()
        compose.awaitText("Metformin 500 mg")

        tab("Records").performClick()
        compose.awaitText("Current medicines")
        compose.onNodeWithContentDescription("Showing Maya Ellison. Switch person").performClick()
        compose.onNode(hasText("Robert Ellison") and hasClickAction()).performClick()
        compose.waitUntil(20_000) { ActivePerson.memberId == "mem-2" }
        compose.awaitText("Current medicines")
        compose.onNode(hasText("Current medicines") and hasClickAction()).performClick()

        compose.awaitText("Lisinopril 10 mg")
        compose.onNodeWithText("Metformin 500 mg").assertDoesNotExist()
        compose.waitForIdle()
        assertEquals("mem-2", ActivePerson.memberId)
    }

    /**
     * A tab's saved stack belongs to the person it was left on. Every Trends row opens
     * a member-scoped route, so restoring Trends after a person was chosen on Today brought back the
     * previous person's tracker — and the route's member then switched the whole app back to them.
     */
    @Test fun trendsReopensAtItsRootForThePersonChosenOnToday() {
        render()
        tab("Track").performClick()
        compose.awaitText("Everything tracked for Maya")
        compose.onNode(hasText("Regimen", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Metformin 500 mg")

        // The bar's own tab, the lowest of the two: Regimen's Today/All control is a "Today" tab too.
        val todayTab = compose.onAllNodes(
            hasText("Today", substring = false) and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Tab),
        ).fetchSemanticsNodes().maxBy { it.boundsInRoot.top }
        compose.onNode(SemanticsMatcher("the bar's Today tab") { it.id == todayTab.id }).performClick()
        compose.awaitText("Robert")
        compose.onNodeWithText("Robert", substring = false).performClick()
        compose.waitUntil(10_000) { ActivePerson.memberId == "mem-2" }

        tab("Track").performClick()
        compose.awaitText("Everything tracked for Robert")
        compose.onNodeWithText("Metformin 500 mg").assertDoesNotExist()
        compose.waitForIdle()
        assertEquals("the selection stays the person just chosen", "mem-2", ActivePerson.memberId)
    }

    @Test fun aMorePushedScreenHasBackAndItReturnsToMore() {
        render(initialDestination = MORE_ROUTE)
        compose.awaitText("SCHEDULE")
        compose.onNode(hasText("Calendar", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.waitUntil(20_000) { compose.onAllNodesWithContentDescription("Back").fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(1)
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("SCHEDULE")
        tab("More").assertIsSelected()
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(0)
    }

    /** Search's own exit is Cancel; the shell's Back on top of it would be a second way out. */
    @Test fun searchHasCancelAndNoSecondBack() {
        render(initialDestination = MORE_ROUTE)
        compose.awaitText("SCHEDULE")
        compose.onNode(hasText("Search", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Cancel")
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(0)
    }
    private fun selectSearchHit(kind: String, memberId: String, itemId: String) {
        api.on("$base/search", """{"query":"fixture","hits":[{"kind":"supplement","regimen_kind":"$kind",
            "id":"$itemId","member_id":"$memberId","title":"Fixture result"}]}""")
        tab("More").performClick()
        // The More tab keeps its back stack (android/CLAUDE.md, shell rule 1): after an earlier search it
        // reopens on that Search screen, whose own exit is Cancel. Start each search from the More list.
        if (compose.onAllNodes(hasText("Search or jump to…")).fetchSemanticsNodes().isNotEmpty()) {
            compose.onNodeWithText("Cancel", substring = false).performClick()
        }
        compose.onNode(hasText("Search", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Search or jump to…").performTextInput("fixture")
        compose.awaitText("Fixture result")
        compose.onNodeWithText("Fixture result").performClick()
    }

    @Test fun searchMedicationOpensExactPersonAndItemThroughMainShell() {
        render()
        selectSearchHit("medication", "mem-2", "lisinopril")
        compose.awaitText("Lisinopril")
        compose.onNodeWithTag("regimen-item-lisinopril").assertIsSelected()
        compose.onNodeWithTag("regimen-history-lisinopril").assertExists()
        assertEquals("mem-2", ActivePerson.memberId)
        org.junit.Assert.assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("DELETE ") || it.startsWith("PATCH ") })
    }

    @Test fun restoredTrackStackCannotReplaceANewSearchPersonsItem() {
        api.onQuery("$base/supplements", mapOf("kind" to "supplement"), """[
            {"id":"vitd","member_id":"mem-1","kind":"supplement","name":"Vitamin D3","active":true,"frequency":"daily","started_on":"2026-08-01"},
            {"id":"magnesium","member_id":"mem-1","kind":"supplement","name":"Magnesium glycinate","active":true,"frequency":"daily","started_on":"2026-08-01"},
            {"id":"s2","member_id":"mem-2","kind":"supplement","name":"Second person vitamin","active":true,"frequency":"daily","started_on":"2026-08-01"}]""")
        render()
        selectSearchHit("medication", "mem-1", "metformin")
        compose.awaitText("Metformin")
        compose.onNodeWithContentDescription("Drag handle").performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.Dismiss) { it() } // History sheet, before switching tabs.
        tab("Records").performClick()
        selectSearchHit("supplement", "mem-2", "s2")
        compose.awaitText("Second person vitamin")
        compose.onNodeWithTag("regimen-item-s2").assertIsSelected()
        compose.onNodeWithTag("regimen-history-s2").assertExists()
        compose.onNodeWithTag("regimen-history-metformin").assertDoesNotExist()
        assertEquals("mem-2", ActivePerson.memberId)
        compose.onNodeWithContentDescription("Drag handle").performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.Dismiss) { it() }
        tab("Records").performClick()
        tab("Track").performClick()
        // The item page came from a search hit pushed onto the Records stack through `goTopWithArgs`, so
        // Track opens at its OWN root - for the person the search chose.
        // What matters is that the Track stack saved earlier (Maya's Metformin) does not come back
        // over the new search item or switch the person back.
        compose.awaitText("Everything tracked for Robert")
        compose.waitForIdle()
        assertEquals("mem-2", ActivePerson.memberId)
        compose.onNodeWithText("Everything tracked for Maya").assertDoesNotExist()
        compose.onNodeWithTag("regimen-history-metformin").assertDoesNotExist()
        compose.onNodeWithTag("regimen-item-metformin").assertDoesNotExist()
    }

    @Test fun restoringHiddenMedicationKeepsSearchPersonAndItem() = restoreHidden("medication", "medications", "mem-2", "lisinopril", "Lisinopril")
    @Test fun restoringHiddenSupplementKeepsSearchPersonAndItem() = restoreHidden("supplement", "supplements", "mem-1", "vitd", "Vitamin D3")
    private fun restoreHidden(kind: String, flag: String, member: String, item: String, label: String) {
        val restored = testSession()
        val hidden = restored.copy(me = restored.me.copy(hidden_features = listOf(flag)))
        val gson = com.google.gson.Gson()
        // Turning a feature on reads the account's current hidden list first and sends a PATCH only
        // when it differs: the server still lists the flag as hidden until that PATCH lands.
        api.on("me", gson.toJson(hidden.me))
        api.on("feature-flags", gson.toJson(restored.featureFlags))
        api.onMethod("me", "PATCH", gson.toJson(restored.me))
        render(session = hidden)
        selectSearchHit(kind, member, item)
        val title = if (kind == "medication") "Medications" else "Supplements"
        compose.awaitText("$title is switched off")
        compose.onNodeWithText(label).assertDoesNotExist()
        compose.onNodeWithText("Turn $title on").performClick()
        compose.awaitText(label)
        compose.onNodeWithTag("regimen-item-$item").assertIsSelected()
        compose.onNodeWithTag("regimen-history-$item").assertExists()
        assertEquals(member, ActivePerson.memberId)
        assertEquals(1, api.requests.count { it == "PATCH me" })
        org.junit.Assert.assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("DELETE ") })
    }

    @Test fun operatorOffSearchHitCannotOfferRestore() {
        api.on("$base/search", """{"query":"fixture","hits":[{"kind":"supplement","regimen_kind":"medication","id":"lisinopril","member_id":"mem-2","title":"Fixture result"}]}""")
        render(session = testSession().copy(featureFlags = mapOf("medications" to false)), initialDestination = "search")
        compose.onNodeWithText("Search or jump to…").performTextInput("fixture")
        compose.awaitText("No matches.")
        compose.onNodeWithText("Fixture result").assertDoesNotExist()
        compose.onNodeWithText("Turn Medications on").assertDoesNotExist()
    }

    @Test fun missingSearchTargetNeverOpensTheFirstItemsHistory() {
        render(session = testSession().copy(role = "viewer"))
        selectSearchHit("medication", "mem-1", "missing")
        compose.awaitText("This item is no longer available.")
        compose.onNodeWithTag("regimen-history-metformin").assertDoesNotExist()
        compose.onNodeWithTag("regimen-item-metformin").assertIsNotSelected()
        org.junit.Assert.assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("DELETE ") || it.startsWith("PATCH ") })
    }

    @Test fun stoppedSearchTargetUsesCanonicalReadOnlyHistory() {
        render(session = testSession(role = "viewer"))
        selectSearchHit("medication", "mem-1", "stopped")
        compose.awaitText("Finished antibiotic")
        compose.onNodeWithTag("regimen-item-stopped").assertIsSelected()
        compose.onNodeWithTag("regimen-history-stopped").assertExists()
        compose.onNodeWithText("Log dose").assertDoesNotExist()
        org.junit.Assert.assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("DELETE ") || it.startsWith("PATCH ") })
    }

}
