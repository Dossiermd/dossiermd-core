package com.dossiermd.ui

import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Group
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.dossiermd.ui.design.PersonMenuAction
import com.dossiermd.ui.design.PersonSwitcherChip
import com.dossiermd.ui.design.SwitchablePerson
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PersonMenuActionsTest {
    @get:Rule val compose = createComposeRule()
    private val people = listOf(SwitchablePerson("mem-1", "Robert Ellison"), SwitchablePerson("mem-2", "Maya Ellison"))

    @Test fun actionsSitBelowThePeopleAndRunOnce() {
        var managed = 0
        compose.renderScreen {
            PersonSwitcherChip(
                people = people, selectedId = "mem-1", onSelect = {}, avatar = { _, _ -> },
                actions = listOf(PersonMenuAction("Manage people…", Icons.Outlined.Group) { managed++ }),
            )
        }
        compose.onNodeWithContentDescription("Showing Robert Ellison. Switch person").performClick()
        compose.onNodeWithText("Maya Ellison").assertExists()
        compose.onNodeWithText("Manage people…").performClick()
        compose.waitForIdle()
        assertEquals(1, managed)
        compose.onNodeWithText("Manage people…").assertDoesNotExist()
    }

    @Test fun shellActionsOmitAddForAViewer() {
        assertEquals(listOf("Manage people…"), shellPersonMenuActions({}, null).map { it.label })
        assertEquals(listOf("Manage people…", "Add a person"), shellPersonMenuActions({}, {}).map { it.label })
    }

    /** Through the REAL shell: a viewer's chip on Trends offers the household's front door but no add,
     *  because a viewer cannot write a person into the unit. */
    @Test fun viewerChipMenuHasNoAddPerson() {
        val base = "families/$FAMILY_ID"
        val api = FakeApi()
            .on("$base/members", """[
              {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
              {"id":"mem-2","display_name":"Maya Ellison"}]""")
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
        ActivePerson.memberId = "mem-1"
        try {
            val vm = testViewModel(api.repository())
            compose.renderScreen(widthDp = 412, heightDp = 900) {
                MainShell(
                    vm, AuthState.LoggedIn(testSession(role = "viewer")),
                    foregroundServices = false, initialDestination = "trends",
                    homeToday = { java.time.LocalDate.of(2026, 9, 7) },
                )
            }
            compose.waitUntil(20_000) {
                compose.onAllNodesWithContentDescription("Showing Robert Ellison. Switch person")
                    .fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithContentDescription("Showing Robert Ellison. Switch person").performClick()
            compose.onNodeWithText("Manage people…").assertExists()
            compose.onNodeWithText("Add a person").assertDoesNotExist()
        } finally {
            api.stop()
            ActivePerson.memberId = null
        }
    }
}
