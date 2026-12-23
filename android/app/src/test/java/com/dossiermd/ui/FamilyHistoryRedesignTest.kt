package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FamilyHistoryRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var destination = ""
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/members", """[
            {"id":"mem-1","display_name":"Robert"},
            {"id":"mem-2","display_name":"Alex"},
            {"id":"mem-3","display_name":"Alex"}]""")
            .on("families/$FAMILY_ID/tree", """{"root_member_id":"mem-1","nodes":[
              {"id":"mem-1","display_name":"Robert","is_self":true,"degree":0,"generation":0},
              {"id":"mem-2","display_name":"Alex","degree":1,"generation":-1},
              {"id":"mem-3","display_name":"Alex","degree":2,"generation":-2}],"edges":[{"from_member_id":"mem-3","to_member_id":"mem-2","relation_type":"parent"},{"from_member_id":"mem-2","to_member_id":"mem-1","relation_type":"parent"}]}""")
            .on("families/$FAMILY_ID/tree/connected", """{"root_logical_id":"mem-1","units":[{"family_id":"$FAMILY_ID","name":"Ellison family"}],"nodes":[],"edges":[]}""")
            .on("families/$FAMILY_ID/records", """[
              {"id":"r1","member_id":"mem-2","record_type":"condition","title":"Type 2 diabetes","is_hereditary":true},
              {"id":"r2","member_id":"mem-3","record_type":"condition","title":"Type 2 diabetes","is_hereditary":true}]""")
            .on("families/$FAMILY_ID/family-history", """{"entries":[]}""")
    }
    @After fun teardown() = api.stop()
    private fun open(theme: ThemeMode = ThemeMode.LIGHT, font: Float = 1f, role: String = "owner") {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = font) {
            FamilyHistoryScreen(repo, testSession(role = role), { destination = it },
                { destination = "tree" })
        }
    }
    /** The summary line reads "Loading family records…" until every source has answered; a golden taken
     *  before that shows a half-loaded screen (CI, 2026-11-05). */
    private fun settle() = compose.waitUntilShowing(20_000) { compose.countOf("Loading family records") == 0 }
    @Test fun namesDoNotCollapseDistinctRelativesAndFooterNavigates() {
        open()
        compose.awaitText("2 relatives")
        compose.onNodeWithText("Type 2 diabetes").assertExists()
        compose.onNodeWithText("Add a relative").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Tree").assertIsDisplayed().assertIsEnabled()
        settle()
        compose.capture("family-heredity")
        compose.onNodeWithText("Tree").performClick()
        Assert.assertEquals("tree", destination)
        // Add a relative opens the two-stage capture in place, not the tree.
        compose.onNodeWithText("Add a relative").performClick()
        compose.awaitText("Save relative")
        Assert.assertEquals("tree", destination)
    }
    /** An old payload without the onset fields reads as unknown on every history row. */
    @Test fun omittedOnsetReadsUnknownInTheDetail() {
        open()
        compose.awaitText("2 relatives")
        compose.onNodeWithText("Type 2 diabetes").performClick()
        compose.onAllNodesWithText("Onset age unknown", substring = true).assertCountEquals(2)
    }
    @Test fun approximateOnsetReadsInHighContrast() {
        api.on("families/$FAMILY_ID/family-history", """{"entries":[
            {"shared_id":"s1","owner_family_id":"other","source_member_id":"x","record_type":"condition","title":"Shared condition","source_member_name":"Maya","degree":1,"onset_age_years":42,"onset_age_precision":"approximate"}]}""")
        val repo = api.repository()
        compose.renderScreen(highContrast = true) {
            FamilyHistoryScreen(repo, testSession(), { destination = it }, { destination = "tree" })
        }
        compose.awaitText("Shared condition")
        settle()
        compose.onNodeWithText("Shared condition").performClick()
        compose.awaitText("Onset around age 42")
        compose.captureDialog("family-history-onset-approximate-high-contrast")
    }
    @Test fun unknownSharedInheritanceIsStillVisible() {
        api.on("families/$FAMILY_ID/family-history", """{"entries":[
            {"shared_id":"s1","record_type":"condition","title":"Shared condition","source_member_name":"Maya"}]}""")
        open()
        compose.awaitText("Shared condition")
        compose.onNodeWithText("Shared condition").performClick()
        compose.onNodeWithText("Inheritance: Unknown").assertExists()
    }
    @Test fun partialSourcesOfferRetryWithoutClaimingCompleteHistory() {
        api.on("families/$FAMILY_ID/records", "{}", statusCode = 503)
        open()
        compose.awaitText("Some family records could not be loaded. The summary may be incomplete.")
        api.on("families/$FAMILY_ID/records", "[]")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("No hereditary conditions recorded in blood relatives yet.")
    }
    @Test fun darkGroupedHistory() {
        open(theme = ThemeMode.DARK)
        compose.awaitText("2 relatives")
        compose.onNodeWithText("Add a relative").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Tree").assertIsDisplayed().assertIsEnabled()
        settle()
        compose.capture("family-heredity-dark")
    }
    @Test fun enlargedHistoryAndDetailRemainReadable() {
        open(font = 2f)
        compose.awaitText("2 relatives")
        compose.onNodeWithText("Add a relative").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Tree").assertIsDisplayed().assertIsEnabled()
        settle()
        compose.capture("family-heredity-large")
        compose.onNodeWithText("Type 2 diabetes").performClick()
        compose.captureDialog("family-heredity-detail-large")
        compose.onNodeWithText("Close").performClick()
    }
    @Test fun viewerCannotAddRelatives() {
        open(role = "viewer")
        compose.awaitText("2 relatives")
        compose.onNodeWithText("Add a relative").assertDoesNotExist()
    }
    @Test fun treeGraphKeepsFullNamesAndPersonNavigation() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            TreeScreen(vm, testSession(onboarding = mapOf("welcome" to "done", "people" to "done"))) { destination = it }
        }
        compose.awaitText("Robert (you)")
        compose.awaitText("2 hereditary flags")
        compose.capture("family-tree")
        compose.onNodeWithText("Robert (you)").performClick()
        Assert.assertEquals("mem-1", destination)
        compose.onNodeWithText("List").performClick()
        compose.onAllNodesWithText("Alex").assertCountEquals(2)
    }
    @Test fun treeLargeGraph() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(fontScale = 2f) {
            TreeScreen(vm, testSession(onboarding = mapOf("welcome" to "done", "people" to "done"))) { destination = it }
        }
        compose.awaitText("Robert (you)")
        compose.awaitText("2 hereditary flags")
        compose.capture("family-tree-large")
        compose.onNodeWithText("Fit to screen").performClick()
        compose.onNodeWithText("Actual size").assertExists()
        compose.capture("family-tree-large-fit")
    }

    /** The person and their relationship are ONE POST /members, so a lost answer retries
     *  that one request under the SAME key and never sends a separate edge. */
    @Test fun relationshipRetryDoesNotCreateThePersonTwice() {
        val prefs = org.robolectric.RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", 0)
        prefs.edit().putBoolean("managed_person_ack", true).commit()
        api.onMethod("families/$FAMILY_ID/members", "POST", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            TreeScreen(vm, testSession(onboarding = mapOf("welcome" to "done", "people" to "done"))) { }
        }
        compose.awaitText("Robert (you)")
        compose.awaitText("2 hereditary flags")
        compose.onNodeWithText("Add a person").performClick()
        compose.onNodeWithContentDescription("Relation picker").performTouchInput { click() }
        compose.onNodeWithText("Father").performClick()
        compose.onNodeWithContentDescription("Of picker").performTouchInput { click() }
        compose.onAllNodesWithText("Robert").onLast().performClick()
        compose.onNodeWithText("Full name").performTextReplacement("Arthur")
        compose.onAllNodesWithText("Date of birth").onLast().performScrollTo()
        compose.onNodeWithText("Year only").performScrollTo().performClick()
        compose.onNodeWithText("Year of birth").performScrollTo().performTouchInput { click() }
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(java.time.LocalDate.now().year - 1950)
        compose.onNodeWithText("1950").performClick()
        compose.onNodeWithText("Add Arthur").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod("families/$FAMILY_ID/members", "POST", """{"id":"new-person","display_name":"Arthur"}""", statusCode = 201)
        compose.retryUnknownWrite()
        // The notice goes as soon as the retry is tapped, so wait for the form to close.
        compose.waitUntilShowing(20_000) { compose.countOf("Add Arthur") == 0 }
        Assert.assertEquals(2, api.requestBodies.count { it.first == "POST" && it.second.substringBefore('?').endsWith("/members") })
        Assert.assertEquals(0, api.requestBodies.count { it.first == "POST" && it.second.substringBefore('?').endsWith("/relationships") })
        Assert.assertTrue(api.requestBodies.last { it.first == "POST" }.third.contains("\"relationship\""))
        api.assertOneCreateKey("families/$FAMILY_ID/members")
        prefs.edit().clear().commit()
    }

    @Test fun treeDarkKeepsConnectorsAndSelfVisible() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK) {
            TreeScreen(vm, testSession(onboarding = mapOf("welcome" to "done", "people" to "done"))) { }
        }
        compose.awaitText("Robert (you)")
        compose.awaitText("2 hereditary flags")
        compose.capture("family-tree-dark")
    }

    @Test fun hereditaryEvidenceBeyondDefaultRecordCapAppearsInActualScreen() {
        val path = "families/$FAMILY_ID/records"
        for (offset in 0..2000 step 500) {
            val count = if (offset == 2000) 1 else 500
            val page = (offset until offset + count).joinToString(",", "[", "]") { index ->
                val hereditary = index == 2000
                val title = if (hereditary) "Beyond-cap diagnosis" else "Ordinary record $index"
                """{"id":"paged-$index","member_id":"mem-2","record_type":"condition","title":"$title","is_hereditary":$hereditary}"""
            }
            api.onQuery(path, mapOf("offset" to offset.toString(), "limit" to "500"), page)
        }
        open()
        compose.awaitText("Beyond-cap diagnosis")
        compose.shows("1 hereditary condition")
        Assert.assertEquals(5, api.requestUrls.count { it.contains("/records?") })
    }

}
