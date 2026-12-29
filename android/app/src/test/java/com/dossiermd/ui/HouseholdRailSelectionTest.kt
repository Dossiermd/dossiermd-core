package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.HouseholdRail
import com.dossiermd.ui.design.RailPerson
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class HouseholdRailSelectionTest {
    @get:Rule val compose = createComposeRule()

    private val scope = PersonSelectionScope("user", "family")

    @Test fun onlyASuccessfulRosterCanReplaceTheSelection() {
        fun resolve(ids: Set<String>?, current: String? = "child", route: String? = null, self: String? = "self", unknown: Boolean = false) =
            resolvedActivePerson("journal/{memberId}", route, current, self, ids, scope, scope, unknown)
        // Loading and failed reads both have no successful roster.
        for (route in listOf(null, "route-person")) org.junit.Assert.assertEquals("child", resolve(null, route = route))
        org.junit.Assert.assertEquals("self", resolve(null, current = null))
        val ids = linkedSetOf("self", "child", "route-person")
        org.junit.Assert.assertEquals("child", resolve(ids))
        org.junit.Assert.assertEquals("route-person", resolve(ids, route = "route-person"))
        org.junit.Assert.assertEquals("child", resolve(ids, route = "outsider"))
        org.junit.Assert.assertEquals("self", resolve(ids, current = "removed"))
        org.junit.Assert.assertEquals("child", resolve(setOf("child"), current = "removed", self = "missing"))
        org.junit.Assert.assertNull(resolve(emptySet(), current = "removed"))
        // While the login's own person isn't known, only a choice counts: the first person never stands in.
        org.junit.Assert.assertNull(resolve(ids, current = null, self = null, unknown = true))
        org.junit.Assert.assertNull(resolve(ids, current = "removed", self = null, unknown = true))
        org.junit.Assert.assertEquals("child", resolve(ids, self = null, unknown = true))
        org.junit.Assert.assertEquals("route-person", resolve(ids, current = null, route = "route-person", self = null, unknown = true))
    }

    @Test fun anotherLoginOrFamilyCannotKeepTheSelectionWhileTheRosterIsUnknown() {
        for (previous in listOf(PersonSelectionScope("another-user", "family"), PersonSelectionScope("user", "another-family"), null)) {
            for (ids in listOf(null, setOf("self", "child"))) {
                org.junit.Assert.assertEquals("self", resolvedActivePerson("journal/{memberId}", null, "child", "self", ids, previous, scope, false))
            }
        }
    }

    @Test fun changingLoginOrFamilyClearsTheStoredSelection() {
        try {
            ActivePerson.bindScope(scope)
            ActivePerson.memberId = "child"
            ActivePerson.bindScope(scope)
            org.junit.Assert.assertEquals("child", ActivePerson.memberId)
            for (next in listOf(PersonSelectionScope("another-user", "family"), PersonSelectionScope("another-user", "another-family"))) {
                ActivePerson.bindScope(next)
                org.junit.Assert.assertNull(ActivePerson.memberId)
                org.junit.Assert.assertEquals(next, ActivePerson.scope)
                ActivePerson.memberId = "child"
            }
        } finally { ActivePerson.clear() }
    }

    @Test fun selectedPersonBeyondFirstFourIsVisibleAndExternalSelectionScrollsBothWays() {
        val people = listOf("Nora", "Evan", "Felix", "Owen", "Casey", "Jordan", "Quinn")
            .map { RailPerson(it, it, it) }
        val selected = mutableStateOf("Casey")
        compose.renderScreen {
            Box(Modifier.width(340.dp)) {
                HouseholdRail(people, selected.value, { selected.value = it.id }, avatar = {})
            }
        }
        compose.waitForIdle()
        compose.onNodeWithContentDescription("Casey, selected").assertIsDisplayed()
        // No truncation or resorting: every roster entry remains composed, in original order.
        people.forEach { compose.onNodeWithText(it.name).assertExists() }
        compose.runOnIdle { selected.value = "Quinn" }
        compose.waitForIdle()
        compose.onNodeWithContentDescription("Quinn, selected").assertIsDisplayed()
        compose.runOnIdle { selected.value = "Nora" }
        compose.waitForIdle()
        compose.onNodeWithContentDescription("Nora, selected").assertIsDisplayed()
        compose.onNodeWithContentDescription("Evan").performClick()
        compose.onNodeWithContentDescription("Evan, selected").assertIsDisplayed()
    }
}
