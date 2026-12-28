package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PersonActionRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val member = MemberDto("mem-1", "Maya Wilson", is_self = true, user_id = "user-1")
    @Before fun setup() {
        api = FakeApi().withEmptyAssessments(); ActivePerson.memberId = "mem-1"
        api.on("$base/members", gson.toJson(listOf(member, MemberDto("mem-2", "Robert Wilson"))))
        api.on("$base/members/mem-1", gson.toJson(member))
        api.on("$base/relationships", "[]")
        api.on("$base/lab-panels", "[]")
    }
    @After fun close() { api.stop(); ActivePerson.memberId = null }
    private fun open() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}, showHouseholdRail = false) }
        compose.awaitText("Log manually")
    }
    /** The record's own tab — no longer a text link under three vital cards. */
    private fun profile() {
        compose.onNode(hasText("Profile", substring = false) and isSelectable()).performClick()
    }
    private fun awaitExpandedProfileReady() {
        // The profile tab's cards load independently and change each row's Y position.
        // Wait for the actual empty fixture to settle before scrolling and injecting a touch.
        compose.awaitText("No records recorded.")
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasProgressBarRangeInfo(androidx.compose.ui.semantics.ProgressBarRangeInfo.Indeterminate))
                .fetchSemanticsNodes().isEmpty()
        }
        compose.waitForIdle()
    }
    private fun writes(method: String, path: String) = api.requestBodies.filter { it.first == method && it.second == "$base/$path" }

    @Test fun profileRecordsAndAllergiesCanCollapseWithoutLosingTheirCards() {
        open(); profile(); awaitExpandedProfileReady()
        compose.onNodeWithText("▾  Records", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("No records recorded.").assertDoesNotExist()
        compose.onNodeWithText("▸  Records", substring = false).performClick()
        compose.onNodeWithText("No records recorded.").assertExists()
        compose.onNodeWithText("▾  Allergies & intolerances", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Add allergy / intolerance").assertDoesNotExist()
        compose.onNodeWithText("▸  Allergies & intolerances", substring = false).performClick()
        compose.onNodeWithText("Add allergy / intolerance").assertExists()
    }

    @Test fun personMeasurementsCanCollapse() {
        api.on("$base/measurements", "[]")
        open()
        compose.awaitText("▸  Charts and recent readings")
        compose.onNodeWithText("No measurements yet.").assertDoesNotExist()
        compose.onNodeWithText("▸  Charts and recent readings", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("No measurements yet.").assertExists()
        compose.onNodeWithText("▾  Charts and recent readings", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("No measurements yet.").assertDoesNotExist()
    }

    @Test fun personMedicationsCanCollapse() {
        api.on("$base/supplements", "[]")
        open()
        compose.onNode(hasText("Meds", substring = false) and isSelectable()).performClick()
        compose.awaitText("No medications yet.")
        compose.onNodeWithText("▾  Medications", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("No medications yet.").assertDoesNotExist()
        compose.onNodeWithText("▸  Medications", substring = false).performClick()
        compose.onNodeWithText("No medications yet.").assertExists()
    }

    @Test fun personEditFailureRetainsDraftAndRetryClosesOnlyOnSuccess() {
        api.onMethod("$base/members/mem-1", "PATCH", "{}", statusCode = 503)
        open()
        compose.onNodeWithText("Edit details").performClick()
        compose.onNodeWithText("Name", substring = false).performTextReplacement("Updated Maya")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Couldn't save this person.")
        compose.onNodeWithText("Updated Maya").assertExists()
        compose.onNodeWithText("Edit person").assertExists()
        api.onMethod("$base/members/mem-1", "PATCH", gson.toJson(member.copy(display_name = "Updated Maya")), statusCode = 200)
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.waitUntil(5000) { compose.onAllNodesWithText("Edit person").fetchSemanticsNodes().isEmpty() }
        assertEquals(2, writes("PATCH", "members/mem-1").size)
        assertEquals(writes("PATCH", "members/mem-1")[0].third, writes("PATCH", "members/mem-1")[1].third)
    }

    @Test fun pendingPersonEditDisablesSaveAndCancelAndWritesOnce() {
        api.onMethod("$base/members/mem-1", "PATCH", gson.toJson(member), bodyDelayMs = 1500)
        open(); compose.onNodeWithText("Edit details").performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        compose.waitUntil(5000) { compose.onAllNodesWithText("Edit person").fetchSemanticsNodes().isEmpty() }
        assertEquals(1, writes("PATCH", "members/mem-1").size)
    }

    @Test fun relationshipFailureKeepsExactSelectedEdgeForRetry() {
        api.onMethod("$base/relationships", "POST", "{}", statusCode = 503)
        open(); profile()
        awaitExpandedProfileReady()
        compose.awaitText("No relationships recorded.")
        compose.onNodeWithText("Add relationship").performScrollTo().assertIsDisplayed().performClick()
        compose.awaitText("This person is the…")
        compose.onNodeWithText("Sibling", substring = false).assertIsDisplayed().performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Sibling", substring = false).assertExists()
        api.onMethod("$base/relationships", "POST", """{"id":"rel-new","from_member_id":"mem-1","to_member_id":"mem-2","relation_type":"sibling","biological":true,"half":false}""", statusCode = 200)
        compose.retryUnknownWrite()
        compose.waitUntil(5000) { compose.onAllNodesWithText("This person is the…").fetchSemanticsNodes().isEmpty() }
        val rows = writes("POST", "relationships")
        assertEquals(2, rows.size); assertEquals(rows[0].third, rows[1].third)
        assertTrue(rows[0].third.contains("sibling"))
    }

    @Test fun relationshipDeletionFailureRetainsConfirmationAndExistingRow() {
        api.on("$base/relationships", """[{"id":"rel-1","from_member_id":"mem-1","to_member_id":"mem-2","relation_type":"partner","biological":true,"half":false}]""")
        api.onMethod("$base/relationships/rel-1", "DELETE", "{}", statusCode = 503)
        open(); profile()
        awaitExpandedProfileReady()
        compose.onNodeWithText("Robert Wilson", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Robert Wilson", substring = false).performClick()
        compose.awaitText("Remove relationship?")
        compose.onNodeWithText("Remove", substring = false).performClick()
        compose.awaitText("Couldn't remove this relationship.")
        compose.onNodeWithText("Remove relationship?").assertExists()
        api.onMethod("$base/relationships/rel-1", "DELETE", "", statusCode = 204)
        api.on("$base/relationships", "[]")
        compose.onNodeWithText("Remove", substring = false).performClick()
        compose.awaitText("No relationships recorded.")
        assertEquals(2, writes("DELETE", "relationships/rel-1").size)
    }

    @Test fun labCreationFailurePreservesAnalyteAndExactRetryPayload() {
        api.onMethod("$base/lab-panels", "POST", "{}", statusCode = 503)
        open(); compose.onNodeWithText("Labs", substring = false).performClick()
        compose.onNodeWithText("Add lab panel").performScrollTo().performClick()
        compose.onNodeWithText("Analyte name").performScrollTo().performTextInput("Custom marker")
        compose.onNodeWithText("Value", substring = false).performScrollTo().performTextInput("6.8")
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Custom marker").assertExists()
        compose.onNodeWithText("6.8", substring = false).assertExists()
        api.onMethod("$base/lab-panels", "POST", """{"id":"panel-new","member_id":"mem-1","panel_type":"custom","panel_name":"Test panel","collected_on":"2026-09-08","results":[]}""", statusCode = 200)
        compose.retryUnknownWrite()
        compose.waitUntil(5000) { compose.onAllNodesWithText("Save results").fetchSemanticsNodes().isEmpty() }
        val rows = writes("POST", "lab-panels")
        assertEquals(2, rows.size); assertEquals(rows[0].third, rows[1].third)
    }
}
