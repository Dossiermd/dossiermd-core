package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SleepShellHeaderParityTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi(); ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null }

    private fun tab(label: String) = compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    @Test fun sleepActualShellHasOnlyOwnControls() = sleep(1f)
    @Test fun sleepActualShellHasOnlyOwnControlsAtTwoTimesText() = sleep(2f)
    private fun sleep(scale: Float) {
        val base = "families/$FAMILY_ID"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        // Three distinct nights: enough for sleepHeadline, and within every preset
        // this test selects (14D/30D custom). Sleep's windows end on the real today and the screen
        // takes no clock, so the nights are dated from today: fixed dates fell out of the 14-day
        // window a fortnight after they were written, and the test with them.
        // These explicit manual asleep totals need reported basis.
        val today = todayDate()
        api.on(
            "$base/sleep-entries",
            """[
              {"id":"n1","member_id":"mem-1","night_of":"${today.minusDays(9)}","source":"manual","duration_basis":"reported","duration_min":410},
              {"id":"n2","member_id":"mem-1","night_of":"${today.minusDays(8)}","source":"manual","duration_basis":"reported","duration_min":410},
              {"id":"n3","member_id":"mem-1","night_of":"${today.minusDays(7)}","source":"manual","duration_basis":"reported","duration_min":410}
            ]""",
        )
        api.on("$base/notifications", "[]")
        val vm = testViewModel(api.repository())
        lateinit var back: OnBackPressedDispatcher
        // The nights are dated from today, so the screenshot must end above the list that shows their dates.
        compose.renderScreen(widthDp = 412, heightDp = if (scale == 1f) 650 else 892, fontScale = scale) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false, initialDestination = TRENDS_ROUTE)
        }
        // Sleep is reached from its Trends row, the way a person reaches it.
        compose.awaitText("Everything tracked for Maya")
        compose.onNode(hasText("Sleep", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Averaging 6h 50m — 1h 10m under your 8h target")
        // The Track pill row (Measurements · All entries · Sleep · …) is gone, and so is the old
        // header's own row of controls: the header holds only the shell's Back and person chip
        // (Sleep's header controls go to "none"). The range lives on the
        // overview card whose chart it changes instead.
        compose.onNode(hasText("Measurements", substring = false) and isSelectable()).assertDoesNotExist()
        compose.onNode(hasText("All entries", substring = false) and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText("Summary window").assertDoesNotExist()
        tab("Track").assertIsSelected()
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
        // The range pill — on the hero card, not the header — defaults to 30 days.
        compose.onNodeWithContentDescription("Time range, 30 days. Change").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Log sleep").performScrollTo().assertIsEnabled()
        // At 2x text, reaching Log sleep scrolls the range pill above the viewport.
        compose.onNodeWithContentDescription("Time range, 30 days. Change").performScrollTo().assertIsDisplayed().performClick()
        compose.onNodeWithText("14 days").assertIsDisplayed().performClick()
        compose.onNodeWithContentDescription("Time range, 14 days. Change").assertIsDisplayed()
        compose.onNodeWithContentDescription("Time range, 14 days. Change").performClick()
        compose.onNodeWithText("Custom…").performClick()
        compose.onNodeWithText("Custom range").assertExists()
        compose.onNodeWithText("From").assertExists()
        compose.onNodeWithText("To").assertExists()
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithContentDescription("Time range, 14 days. Change").assertIsDisplayed()
        compose.awaitText("Averaging 6h 50m — 1h 10m under your 8h target")
        compose.onNodeWithText("Log sleep").performScrollTo().assertIsDisplayed()
        compose.capture(if (scale == 1f) "sleep-shell-header-light" else "sleep-shell-header-large")
        compose.onNodeWithText("Log sleep").performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithContentDescription("Close").performClick()
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        // Back returns to the Trends library, not to Today and not out of the tab.
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Everything tracked for Maya")
        tab("Track").assertIsSelected()
        compose.onNodeWithText("Averaging 6h 50m — 1h 10m under your 8h target").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    /**
     * The one row of sub-views a hub still carries selects the child a PERSON route resolves to: a
     * member segment (and any query) is the same sub-view as the bare child, so opening a hub for a
     * person never shows a row with nothing selected. The Track pill row pinned the same rule for
     * `measurements/{memberId}?metric={metric}`; Measurements is a plain Trends tracker now, so the
     * rule is held on the hub that has the most sub-views.
     */
    @Test fun aHubChildOpenedForAPersonSelectsItsOwnSubView() {
        val base = "families/$FAMILY_ID"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("$base/notifications", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 892) {
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false, initialDestination = "exercise/mem-1")
        }
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasText("Overview", substring = false) and isSelectable()).fetchSemanticsNodes().isNotEmpty()
        }
        // A read that lands during the tap redraws the header, and the tap is lost.
        compose.settleFakeApi()
        compose.onNode(hasText("Overview", substring = false) and isSelectable()).assertIsSelected()
        compose.onNode(hasText("Strength", substring = false) and isSelectable()).assertIsNotSelected().performClick()
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasText("Strength", substring = false) and isSelectable() and isSelected())
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(hasText("Overview", substring = false) and isSelectable()).assertIsNotSelected()
        tab("Track").assertIsSelected()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }
}
