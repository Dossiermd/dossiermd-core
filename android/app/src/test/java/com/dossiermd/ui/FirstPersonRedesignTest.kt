package com.dossiermd.ui

import android.content.Context
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FirstPersonRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", Context.MODE_PRIVATE)
            .edit().putBoolean("managed_person_ack", true).commit()
        api = FakeApi().on("$base/members", "[]").on("$base/tree", """{"root_member_id":"mem-1","nodes":[],"edges":[]}""")
        PendingAdd.target = "person"
    }
    @After fun close() { api.stop(); PendingAdd.target = null }
    private fun render() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { TreeScreen(vm, testSession(selfMemberId = null).copy(featureFlags = mapOf("family_history" to false)), {}) }
    }
    private fun fillFirstPerson() {
        compose.awaitText("Start this family's first person record.")
        compose.onNodeWithText("Relation", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Full name").performTextReplacement("First Person")
        compose.onNodeWithText("Year only").performScrollTo().performClick()
        compose.onNodeWithText("Year of birth").performScrollTo().performTouchInput { click() }
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(LocalDate.now().year - 1987)
        compose.onNodeWithText("1987").performClick()
        compose.onNodeWithText("Sex at birth").performScrollTo().performTouchInput { click() }
        // The picker's "Unknown" option (the birth-date field also offers an "Unknown" chip).
        compose.onAllNodesWithText("Unknown", substring = false).onLast().performClick()
        compose.onNodeWithText("Add First").assertIsEnabled()
    }
    @Test fun firstPersonWritesNoInventedRelationshipAndConsumesQuickAddOnce() {
        api.onMethod("$base/members", "POST", """{"id":"first","display_name":"First Person","sex":"unknown","birth_year":1987}""")
        render(); fillFirstPerson()
        // First-person creation uses the same full-page editor as anchored creation,
        // but must not introduce a relation selector or an invented edge.
        val surface = compose.onNodeWithTag("editor-surface").getUnclippedBoundsInRoot()
        Assert.assertEquals(0f, surface.top.value, 0f)
        Assert.assertEquals(0f, surface.left.value, 0f)
        compose.onNodeWithText("Add First").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsDisplayed().assertIsEnabled()
        compose.waitForIdle()
        compose.captureDialog("person-add-first-record")
        compose.onNodeWithText("Add First").performClick()
        compose.waitUntilShowing(5000) { api.requests.any { it == "POST $base/members" } &&
            compose.onAllNodesWithText("Full name").fetchSemanticsNodes().isEmpty() }
        Assert.assertFalse(api.requests.any { it == "POST $base/relationships" })
        Assert.assertNull(PendingAdd.target)
        Assert.assertEquals(1, api.requests.count { it == "POST $base/members" })
    }
    @Test fun quotaRejectionRetainsFirstPersonDraftForExactRetry() {
        render(); fillFirstPerson()
        api.on("$base/members", "{}", statusCode = 403)
        compose.onNodeWithText("Add First").performClick()
        compose.awaitText("Couldn't save. Your details are still here.")
        compose.onNodeWithText("First Person").assertExists()
        // Frozen on the sent bytes: Add waits, Retry resends the same attempt.
        compose.onNodeWithText("Add First").assertIsNotEnabled()
        api.on("$base/members", "[]")
        api.onMethod("$base/members", "POST", """{"id":"first","display_name":"First Person"}""")
        compose.retryUnknownWrite()
        compose.waitUntilShowing(5000) { api.requests.count { it == "POST $base/members" } == 2 &&
            compose.onAllNodesWithText("Full name").fetchSemanticsNodes().isEmpty() }
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == "$base/members" }
        Assert.assertEquals(writes[0].third, writes[1].third)
        Assert.assertFalse(api.requests.any { it == "POST $base/relationships" })
    }
    @Test fun delayedCreateUsesSubmittedRelationshipAndFreezesTheFieldsMeanwhile() {
        val roster = """[{"id":"anchor-a","display_name":"Anchor A"},{"id":"anchor-b","display_name":"Anchor B"}]"""
        api.on("$base/members", roster)
        api.onMethod("$base/members", "POST", """{"id":"sibling","display_name":"Submitted Sister"}""")
        render()
        compose.awaitText("Described by their relation to someone you track")
        // Not onNodeWithText("Relation"): the SectionCard title wrapping this field is now
        // ALSO announced as "Relation" in natural case (Common.kt SectionLabel a11y fix), so a
        // bare text match is ambiguous between the heading and the picker. The picker's own
        // overlay carries a unique content description (SearchablePicker.kt), the same
        // convention every other picker field in this suite is already targeted by.
        compose.onNodeWithContentDescription("Relation picker").performScrollTo().performTouchInput { click() }
        compose.onNodeWithText("Sister", substring = false).performClick()
        // No implicit anchor: "Of" is chosen deliberately.
        compose.onNodeWithContentDescription("Of picker").performScrollTo().performTouchInput { click() }
        compose.onAllNodesWithText("Anchor A").onLast().performClick()
        compose.onNodeWithText("Full name").performTextReplacement("Submitted Sister")
        compose.onNodeWithText("Year only").performScrollTo().performClick()
        compose.onNodeWithText("Year of birth").performScrollTo().performTouchInput { click() }
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(LocalDate.now().year - 1987)
        compose.onNodeWithText("1987").performClick()
        // Hold only this create response while the still-editable form changes.
        api.on("$base/members", roster, bodyDelayMs = 6000)
        compose.onNodeWithText("Add Submitted").performClick()
        compose.waitUntilShowing(3000) { api.requests.contains("POST $base/members") }
        // The form is frozen on what was sent while the create is in flight: the relationship
        // switches cannot be changed, and the relationship rides in that one member POST.
        compose.onNodeWithContentDescription("Half sibling", substring = false)
            .performScrollTo().assertIsOff().assertIsNotEnabled()
        compose.onNodeWithContentDescription("Biological relative", substring = false)
            .performScrollTo().assertIsOn().assertIsNotEnabled()
        val body = api.requestBodies.first { it.first == "POST" && it.second == "$base/members" }.third
        val edge = com.google.gson.Gson().fromJson(body, com.dossiermd.data.FamilyMemberCreate::class.java).relationship!!
        Assert.assertEquals("anchor-a", edge.other_member_id)
        Assert.assertEquals("sibling", edge.relation_type)
        Assert.assertFalse(edge.half)
        Assert.assertTrue(edge.link_shared_parents)
        Assert.assertTrue(edge.biological)
        Assert.assertEquals(1, api.requests.count { it == "POST $base/members" })
        Assert.assertFalse(api.requests.any { it == "POST $base/relationships" })
    }

    @Test fun unavailableRosterNeverOpensUnanchoredCreationForm() {
        api.on("$base/members", "{}", statusCode = 503)
        render()
        compose.awaitText("Could not load people. Try again before adding a person.")
        compose.onNodeWithText("Full name").assertDoesNotExist()
        api.on("$base/members", "[]")
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText("Start this family's first person record.")
        compose.onNodeWithText("Full name").assertExists()
    }
}
