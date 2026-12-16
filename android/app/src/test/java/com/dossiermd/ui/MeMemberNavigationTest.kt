package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MeMemberNavigationTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        val base = "families/$FAMILY_ID"
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true,"user_id":"user-1","birth_date":"1987-01-01","sex":"female"},{"id":"mem-2","display_name":"Robert Ellison"}]""")
        api.onQuery("$base/supplements", mapOf("kind" to "medication", "member_id" to "mem-1"), """[{"id":"med","member_id":"mem-1","kind":"medication","name":"Sumatriptan","active":true,"dose":50,"dose_unit":"mg","frequency":"as_needed"}]""")
        api.onQuery("$base/supplements", mapOf("kind" to "supplement", "member_id" to "mem-1"), """[{"id":"sup","member_id":"mem-1","kind":"supplement","name":"Vitamin D3","active":true,"dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"doses_today":1}]""")
        api.on("$base/records", """[{"id":"allergy","member_id":"mem-1","record_type":"allergy","title":"Penicillin"}]""")
        api.on("$base/events", """[{"id":"appointment","member_id":"mem-1","event_type":"appointment","title":"Annual review","scheduled_for":"2026-09-26","status":"scheduled"}]""")
    }
    @After fun cleanup() { api.stop(); ActivePerson.clear() }
    @Test fun selfCountsAndTakingIgnoreAnotherSelectedHouseholdMember() = exercise(false)
    @Test fun expandedSelfActionsRemainScopedAndReachableAtDoubleText() = exercise(true)

    private fun exercise(large: Boolean) {
        val routes = mutableListOf<String>()
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        val lostIdentity: (String) -> Unit =
            { fail("Personal action fell back to an unscoped destination") }
        compose.renderScreen(widthDp=412, heightDp=892, theme=if(large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale=if(large) 2f else 1f) {
            MeScreen(vm, testSession(), {}, lostIdentity, lostIdentity, lostIdentity,
                {}, {}, lostIdentity, {}, lostIdentity, {},
                today=LocalDate.of(2026,9,7), hour=14,
                onOpenMemberSection={ member, section -> routes += meMemberSectionRoute(member, section) })
        }
        compose.awaitText("Sumatriptan · 50 mg")
        compose.awaitText("Vitamin D3 · 1000 IU")
        // Automatic follows the confirmed account country, then the device locale.
        compose.awaitText(fmtShortDate("2026-09-26"))
        compose.onNodeWithText("Maya Ellison").assertExists()
        assertEquals("mem-2", ActivePerson.memberId)
        compose.capture(if(large) "me-self-targets-dark-large" else "me-self-targets-light")
        fun click(label: String) {
            val button = hasClickAction() and hasAnyDescendant(hasText(label, substring=false))
            compose.onNode(button, useUnmergedTree=true).performScrollTo().performClick()
        }
        click("Medications"); click("Supplements"); click("Allergies")
        click("Sumatriptan · 50 mg"); click("Vitamin D3 · 1000 IU")
        if(large) compose.capture("me-self-targets-dark-large-taking")
        assertEquals(listOf("medications", "supplements", "allergies", "medications", "supplements").map { "$it/mem-1" }, routes)
        compose.onNodeWithText("More about your health").performScrollTo().performClick()
        // Expanded Manage actions use the same self-specific callbacks as compact counts.
        for (section in listOf("medications", "supplements", "allergies")) {
            val before = routes.size
            compose.onAllNodesWithText("Manage")[listOf("medications", "supplements", "allergies").indexOf(section)]
                .performScrollTo().performClick()
            assertEquals(before+1, routes.size)
            assertEquals("$section/mem-1", routes.last())
        }
        compose.onNodeWithText("Medical history").performScrollTo().performClick()
        compose.onNodeWithText("Immunisations").performScrollTo().performClick()
        assertEquals(listOf("medical-history/mem-1", "immunizations/mem-1"), routes.takeLast(2))
        assertEquals("mem-2", ActivePerson.memberId)
        assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("PUT ") || it.startsWith("DELETE ") })
    }
}
