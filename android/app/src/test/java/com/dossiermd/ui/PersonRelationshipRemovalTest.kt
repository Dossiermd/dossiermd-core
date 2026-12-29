package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

/** Removing a sibling link from a person's page, and Edit details' check of impossible dates. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PersonRelationshipRemovalTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    private fun member(id: String, name: String, extra: String = "") = """{"id":"$id","display_name":"$name"$extra}"""
    private val alex = member("mem-1", "Alex", ""","is_self":true,"user_id":"user-1","birth_year":1990""")

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("$base/members", "[$alex,${member("sam", "Sam")},${member("mum", "Rosa")}]")
        api.on("$base/members/mem-1", alex)
        api.on("$base/lab-panels", "[]")
        api.on("$base/relationships", """[
            {"id":"s","from_member_id":"mem-1","to_member_id":"sam","relation_type":"sibling"},
            {"id":"p1","from_member_id":"mum","to_member_id":"mem-1","relation_type":"parent"},
            {"id":"p3","from_member_id":"mum","to_member_id":"sam","relation_type":"parent"}
        ]""")
        for (id in listOf("s", "p1", "p3")) api.onMethod("$base/relationships/$id", "DELETE", "{}")
    }

    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }

    private fun open() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}, showHouseholdRail = false) }
        compose.awaitText("Log manually")
    }

    private fun askToRemoveSam() {
        open()
        compose.onNodeWithText("Profile").performClick()
        compose.awaitText("Tap a relationship to remove it.")
        compose.onNode(hasText("Sam") and hasText("Sibling")).performScrollTo().performClick()
        compose.awaitText("Remove relationship?")
    }

    private fun confirm() = compose.onNode(hasText("Remove") and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
    private fun deletes() = api.requests.filter { it.startsWith("DELETE") }.map { it.substringAfterLast("/") }

    @Test fun onlyTheTickedParentLinksGoAndTheSiblingLinkGoesFirst() {
        askToRemoveSam()
        compose.onNodeWithText(sharedParentsNote(listOf("Rosa"))).assertExists()
        compose.onNodeWithText("Rosa — parent of Alex").assertIsOff()
        compose.onNodeWithText("Rosa — parent of Sam").performScrollTo().performClick()
        compose.onNodeWithText("Rosa — parent of Sam").assertIsOn()
        confirm()
        compose.waitUntil(10_000) { deletes().size == 2 }
        assertEquals(listOf("s", "p3"), deletes())
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Remove relationship?").fetchSemanticsNodes().isEmpty() }
    }

    @Test fun aParentLinkThatFailsIsReportedAfterTheSiblingLinkIsGone() {
        api.onMethod("$base/relationships/p3", "DELETE", "{}", 503)
        askToRemoveSam()
        compose.onNodeWithText("Rosa — parent of Sam").performScrollTo().performClick()
        compose.onNodeWithText("Rosa — parent of Alex").performScrollTo().performClick()
        confirm()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Remove relationship?").fetchSemanticsNodes().isEmpty() }
        assertEquals("one that fails doesn't stop the rest", listOf("s", "p3", "p1"), deletes().distinct())
        assertEquals(PARENT_LINKS_LEFT, ShadowToast.getTextOfLatestToast())
    }

    @Test fun aRefusedSiblingRemovalKeepsTheQuestionOpenAndTouchesNoParentLink() {
        api.onMethod("$base/relationships/s", "DELETE", "{}", 503)
        askToRemoveSam()
        compose.onNodeWithText("Rosa — parent of Sam").performScrollTo().performClick()
        confirm()
        compose.awaitText("Couldn't remove this relationship.")
        assertEquals(listOf("s"), deletes().distinct())
        // Leaving after a failure reads the list again: some of it may have been removed.
        val reads = api.requests.count { it == "GET $base/relationships" }
        compose.onNodeWithText("Cancel").performClick()
        compose.waitUntil(10_000) { api.requests.count { it == "GET $base/relationships" } > reads }
    }

    @Test fun editDetailsSaysWhatIsWrongWithADateBeforeSave() {
        open()
        compose.onNodeWithText("Edit details").performClick()
        compose.awaitText("Edit person")
        compose.onNodeWithText("Save", substring = false).assertIsEnabled()
        compose.onNodeWithContentDescription("Year of birth picker").performScrollTo().performClick()
        compose.onAllNodes(hasScrollToNodeAction()).onLast().performScrollToNode(hasText("1901"))
        compose.onNodeWithText("1901").performClick()
        compose.awaitText("This person would be over 120 years old. Mark them as deceased or correct when they were born.")
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
    }
}
