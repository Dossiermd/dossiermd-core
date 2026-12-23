package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The newborn card's Sleep tile sits in a grid of ONE-TAP LOGS, beside Nurse, Bottle and
 * Nappy. It used to navigate to `sleep/{id}` — the sleep overview — so the one action in that grid
 * that a 3 a.m. parent could not complete in one tap was the one that looked identical to the rest.
 * Driven through the real shell, because a callback injected into the screen proves nothing about
 * the route the shell actually registers.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class NewbornSleepActionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Theo Ellison","is_self":true,"birth_date":"2026-08-01"}]""")
            .on("$base/newborn-logs", "[]")
            .on("$base/sleep-entries", "[]")
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
    }

    @After fun cleanup() {
        api.stop(); ActivePerson.memberId = null; PendingAdd.target = null; PendingNav.route = null
    }

    @Test fun theNewbornSleepTileOpensTheSleepLoggerForTheBaby() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 900) {
            DossierMDTheme {
                MainShell(
                    vm,
                    AuthState.LoggedIn(testSession()),
                    foregroundServices = false,
                    initialDestination = "newborn",
                )
            }
        }
        compose.awaitText("Since last feed")
        // The screen's own quick-log button, not the "Sleep" pill in the Track group row the
        // shell now carries inside every hub.
        compose.onNode(hasText("Sleep", substring = false) and hasClickAction() and !isSelectable())
            .performScrollTo().performClick()
        // The logger itself, not the overview it used to land on.
        compose.awaitText("Log sleep")
        compose.onNode(hasText("Log sleep", substring = false) and hasAnyAncestor(isDialog())).assertExists()
    }
}
