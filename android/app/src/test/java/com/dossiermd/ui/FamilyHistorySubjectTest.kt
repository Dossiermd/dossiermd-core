package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.DossierMDTheme
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

/** Family history is rooted at a validated SUBJECT, and inspecting a relative from it never
 *  changes the global person selection. Twins: web `familyHistoryNavigation.test.ts` /
 *  `FamilyHistoryPage.test.tsx`, iOS `PersonContextRouteTests.swift`. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FamilyHistorySubjectTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val sessionScope = PersonSelectionScope("user-1", FAMILY_ID)

    @Before fun setup() {
        OfflineState.markOnline()
        PendingNav.route = null
        api = FakeApi()
            .on("$base/members", """[
              {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
              {"id":"mem-2","display_name":"Maya Ellison"},
              {"id":"mem-3","display_name":"Tom Ellison"}]""")
            .on("$base/members/mem-3", """{"id":"mem-3","display_name":"Tom Ellison"}""")
            .on("$base/notifications", "[]").on("$base/usage", "{}").on("$base/records", "[]")
            .on("$base/family-history", """{"entries":[]}""")
            .on("$base/tree", """{"root_member_id":"mem-2","nodes":[
              {"id":"mem-2","display_name":"Maya Ellison","degree":0,"generation":0},
              {"id":"mem-3","display_name":"Tom Ellison","degree":1,"generation":-1}],"edges":[]}""")
            .on("$base/tree/connected", """{"root_logical_id":"mem-1","units":[],"nodes":[],"edges":[]}""")
    }
    @After fun teardown() { api.stop(); ActivePerson.clear(); PendingNav.route = null }

    private fun roots(path: String) = api.requestUrls.map { it.toHttpUrl() }
        .filter { it.encodedPath.trimStart('/') == path }.map { it.queryParameter("root_member_id") }

    @Test fun subjectResolutionValidatesAgainstTheRoster() {
        assertEquals(FamilyHistorySubject.Resolved("self"), familyHistorySubject(null, "self", null))
        assertEquals(FamilyHistorySubject.Resolved("self"), familyHistorySubject("self", "self", null))
        assertEquals(FamilyHistorySubject.Pending, familyHistorySubject("mem-2", "self", null))
        assertEquals(FamilyHistorySubject.Resolved("mem-2"), familyHistorySubject("mem-2", "self", listOf("self", "mem-2")))
        // A foreign or deleted subject (or an unreadable roster) never roots a read.
        assertEquals(FamilyHistorySubject.Resolved("self"), familyHistorySubject("foreign", "self", listOf("self", "mem-2")))
        assertEquals(FamilyHistorySubject.Resolved("self"), familyHistorySubject("mem-2", "self", emptyList()))
    }

    @Test fun contextualRouteAndBackLabel() {
        assertEquals("history/person/mem-3?subject=mem-2", familyHistoryPersonRoute("mem-3", "mem-2"))
        assertEquals("history/person/a%2Fb?subject=c%3Fd", familyHistoryPersonRoute("a/b", "c?d"))
        assertEquals("history/person/mem-3", familyHistoryPersonRoute("mem-3", null))
        assertEquals(tabOwning("history"), tabOwning("history/person/mem-3?subject=mem-2"))
        assertEquals(tabOwning("history"), tabOwning(FAMILY_HISTORY_PERSON_ROUTE))
        val roster = listOf(MemberDto("mem-1", "Robert Ellison", is_self = true), MemberDto("mem-2", "Maya Ellison"))
        assertEquals("Back to Maya Ellison's family history", familyHistoryBackLabel("mem-2", roster))
        assertEquals("Back to Robert Ellison's family history", familyHistoryBackLabel("mem-1", roster))
        assertNull(familyHistoryBackLabel("foreign", roster))
        assertNull(familyHistoryBackLabel("mem-2", null))
    }

    @Test fun screenSendsTheSubjectAndHandsItToTheRelative() {
        var opened: Pair<String, String?>? = null
        val repo = api.repository()
        compose.renderScreen { FamilyHistoryScreen(repo, testSession(), subjectMemberId = "mem-2", onOpenRelative = { r, s -> opened = r to s }) }
        compose.awaitText("Tom Ellison")
        compose.awaitText("Maya Ellison") // the eyebrow names a non-self subject
        assertTrue(roots("$base/family-history").all { it == "mem-2" } && roots("$base/family-history").isNotEmpty())
        assertTrue(roots("$base/tree").all { it == "mem-2" } && roots("$base/tree").isNotEmpty())
        compose.onNodeWithText("Tom Ellison").performClick()
        assertEquals("mem-3" to "mem-2", opened)
    }

    @Test fun aForeignSubjectFallsBackToTheCaller() {
        val repo = api.repository()
        compose.renderScreen { FamilyHistoryScreen(repo, testSession(), subjectMemberId = "foreign") }
        compose.waitUntilShowing(20_000) { roots("$base/family-history").isNotEmpty() }
        assertEquals(listOf("mem-1"), roots("$base/family-history").distinct())
        assertTrue("a foreign id never reaches the server", api.requestUrls.none { "foreign" in it })
    }

    private fun renderShell(session: Session, selected: String) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 900, fontScale = 2f) {
            MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false,
                initialDestination = RECORDS_ROUTE, homeToday = { LocalDate.of(2026, 10, 16) })
        }
        compose.waitForIdle()
        // The caller deliberately selected [selected] before opening family history.
        compose.runOnIdle { ActivePerson.bindScope(sessionScope); ActivePerson.memberId = selected }
        compose.settleFakeApi() // Records reads again for them, and its rows move
        compose.onNode(hasText("Family history", substring = false) and hasClickAction()).performScrollTo().performClick()
    }

    @Test fun inspectingARelativeKeepsTheGlobalSelectionAndBackReturnsToTheSubject() {
        renderShell(testSession(), selected = "mem-2")
        compose.awaitText("Tom Ellison")
        compose.settleFakeApi() // the tree names Tom too, and may land first
        assertTrue("roots ${roots("$base/family-history")} selection ${ActivePerson.memberId}",
            roots("$base/family-history").isNotEmpty() && roots("$base/family-history").all { it == "mem-2" })
        compose.onNodeWithText("Tom Ellison").performScrollTo().performClick()
        compose.awaitText("Back to Maya Ellison's family history")
        compose.capture("family-history-context-back-large")
        assertEquals("inspecting a relative must not select them", "mem-2", ActivePerson.memberId)
        compose.onNodeWithText("Back to Maya Ellison's family history").performClick()
        compose.awaitText("Family & heredity")
        assertEquals("mem-2", ActivePerson.memberId)
        assertTrue(roots("$base/family-history").all { it == "mem-2" })
    }

    @Test fun theChipChangesWhoseHistoryIsShown() {
        renderShell(testSession(), selected = "mem-2")
        compose.awaitText("Tom Ellison")
        compose.onNodeWithContentDescription("Showing Maya Ellison. Switch person").performClick()
        compose.onNodeWithText("Robert Ellison", substring = false).performClick()
        compose.waitUntilShowing(20_000) { roots("$base/family-history").lastOrNull() == "mem-1" }
        compose.onNodeWithContentDescription("Showing Robert Ellison. Switch person").assertExists()
        assertEquals("mem-1", ActivePerson.memberId)
    }

    @Test fun comingBackFromAPageThatSelectedTheRelativeSelectsTheSubjectAgain() {
        renderShell(testSession(), selected = "mem-2")
        compose.awaitText("Tom Ellison")
        compose.settleFakeApi()
        compose.onNodeWithText("Tom Ellison").performScrollTo().performClick()
        compose.awaitText("Back to Maya Ellison's family history")
        // What a tracker opened from the relative's page does.
        compose.runOnIdle { ActivePerson.memberId = "mem-3" }
        compose.onNodeWithText("Back to Maya Ellison's family history").performClick()
        compose.awaitText("Family & heredity")
        compose.waitUntilShowing(20_000) { ActivePerson.memberId == "mem-2" }
        compose.settleFakeApi()
        assertTrue(roots("$base/family-history").all { it == "mem-2" })
    }

    @Test fun aPageOpenedOverTheHistorySelectsItsPersonWithoutMovingTheSubject() {
        renderShell(testSession(), selected = "mem-2")
        compose.awaitText("Tom Ellison")
        compose.settleFakeApi()
        // Opened straight from the history: both pages are composed while one leaves.
        compose.runOnIdle { PendingNav.route = "measurements/mem-3" }
        compose.waitUntilShowing(20_000) { ActivePerson.memberId == "mem-3" }
        compose.settleFakeApi()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Family & heredity")
        compose.waitUntilShowing(20_000) { ActivePerson.memberId == "mem-2" }
        compose.settleFakeApi()
        assertTrue(roots("$base/family-history").all { it == "mem-2" })
    }

    @Test fun someonePickedWhileTheHistoryIsStillArrivingStands() {
        renderShell(testSession(), selected = "mem-2")
        compose.awaitText("Tom Ellison")
        compose.settleFakeApi()
        compose.onNodeWithText("Tom Ellison").performScrollTo().performClick()
        compose.awaitText("Back to Maya Ellison's family history")
        compose.settleFakeApi()
        compose.mainClock.autoAdvance = false
        compose.onNodeWithText("Back to Maya Ellison's family history").performClick()
        compose.mainClock.advanceTimeBy(64)
        // Both pages are drawn, each with its header: the history has not settled.
        compose.onAllNodesWithContentDescription("Showing Maya Ellison. Switch person").assertCountEquals(2)
        compose.runOnIdle { ActivePerson.memberId = "mem-1" } // what the chip does
        compose.mainClock.autoAdvance = true
        compose.waitUntilShowing(20_000) { roots("$base/family-history").lastOrNull() == "mem-1" }
        assertEquals("mem-1", ActivePerson.memberId)
    }

    @Test fun aRestartedAppKeepsTheSubject() {
        val vm = testViewModel(api.repository())
        val restoration = StateRestorationTester(compose)
        RuntimeEnvironment.setQualifiers("+w412dp-h900dp")
        restoration.setContent {
            DossierMDTheme {
                MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false,
                    initialDestination = RECORDS_ROUTE, homeToday = { LocalDate.of(2026, 10, 16) })
            }
        }
        compose.waitForIdle()
        compose.runOnIdle { ActivePerson.bindScope(sessionScope); ActivePerson.memberId = "mem-2" }
        compose.settleFakeApi()
        compose.onNode(hasText("Family history", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Tom Ellison")
        compose.settleFakeApi()
        // The selection lives in the process; only the page's own state is saved.
        compose.runOnIdle { ActivePerson.memberId = null }
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText("Tom Ellison")
        compose.waitUntilShowing(20_000) { ActivePerson.memberId == "mem-2" }
        compose.settleFakeApi()
        assertEquals("mem-2", ActivePerson.memberId)
        assertEquals("mem-2", roots("$base/family-history").last())
    }
}
