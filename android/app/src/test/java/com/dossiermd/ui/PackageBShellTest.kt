package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Drive the real shell's connectivity and visible tab controls. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PackageBShellTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/records", """[{"id":"allergy-1","member_id":"mem-1","record_type":"allergy","title":"Peanut allergy","details":{"severity":"severe"}}]""")
            .on("$base/events", "[]")
            .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    private fun render(route: String, offline: Boolean = false) {
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        if (offline) OfflineState.markOffline(123L)
        compose.renderScreen(widthDp = 412, heightDp = 1000) {
            MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, initialDestination = route)
        }
    }

    private fun tab(label: String) = compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    @Test fun mountedAllergyRemainsReadableAcrossTwoConnectivityCycles() {
        render(Dest.Allergies.route)
        compose.awaitText("Peanut allergy")
        repeat(2) {
            compose.runOnIdle { OfflineState.markOffline(123L) }
            compose.onNodeWithText("Peanut allergy").assertExists()
            compose.runOnIdle { OfflineState.markOnline() }
            compose.onNodeWithText("Peanut allergy").assertExists()
        }
        assertTrue(api.requestBodies.none { it.first != "GET" })
    }

    @Test fun freshUncachedDestinationNamesTheMissingData() {
        render(Dest.Labs.route, offline = true)
        compose.awaitText("Lab results are not cached on this device.")
        compose.onNodeWithText("Everything already saved on this device is still available.", substring = true).assertDoesNotExist()
    }

    @Test fun offlineSearchStillOffersLocalGoTo() {
        render(Dest.Search.route, offline = true)
        compose.awaitText("Go to")
        compose.onNode(hasText("Calendar", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Calendar")
        tab("More").assertIsSelected()
        assertTrue(api.requestBodies.none { it.first != "GET" })
    }

    @Test fun eventQuickAddDoesNotPoisonTheSavedTrendsStack() {
        render(TRENDS_ROUTE)
        compose.awaitText("Everything tracked for Maya")
        compose.onNode(hasText("Exercise", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Overview")
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.onNode(hasText("Event", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performScrollTo().performClick()
        compose.waitUntil(20_000) { compose.onAllNodesWithTag("entry-page").fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasContentDescription("Close") and hasAnyAncestor(hasTestTag("entry-page"))).performClick()
        tab("More").assertIsSelected()
        tab("Today").performClick()
        tab("Track").performClick()
        compose.awaitText("Overview")
        tab("Track").assertIsSelected()
        tab("Track").performClick()
        compose.awaitText("Everything tracked for Maya")
        tab("Track").assertIsSelected()
        assertTrue(api.requestBodies.none { it.first != "GET" })
    }
}
