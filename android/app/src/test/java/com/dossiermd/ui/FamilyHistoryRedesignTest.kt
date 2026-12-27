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
        settle()
        compose.onNodeWithText("Shared condition").performClick()
        compose.onNodeWithText("Inheritance: Unknown").assertExists()
    }
    /** #200: an undated share is never dated by the day it was shared, and an in-law's entry says so. */
    @Test fun sharedTimelineNamesTheShareDateAndTheRelation() {
        api.on("families/$FAMILY_ID/family-history", """{"entries":[
            {"shared_id":"s1","owner_family_id":"o","owner_family_name":"the Smiths","source_member_id":"a","source_member_name":"Maya","degree":null,"relatedness_known":true,"record_type":"condition","title":"Glaucoma","shared_at":"2024-02-03T10:00:00Z"},
            {"shared_id":"s2","owner_family_id":"o","owner_family_name":"the Smiths","source_member_id":"b","source_member_name":"Nils","degree":null,"relatedness_known":false,"record_type":"condition","title":"Asthma","occurred_on":"2019-03-12","shared_at":"2024-02-03T10:00:00Z"}]}""")
        open()
        compose.awaitText("Asthma")
        // Not a close blood relative: on the timeline only, never in the hereditary list.
        compose.onNodeWithText("Glaucoma").assertDoesNotExist()
        settle()
        compose.onNodeWithText("Shared family history").performScrollTo().performClick()
        val shared = fmtDate("2024-02-03T10:00:00Z")
        val maya = "Maya · Not a close blood relative · shared by the Smiths · Date unknown · shared $shared · Onset age unknown"
        compose.awaitText(maya)
        compose.onNodeWithText("Nils · Relationship unknown · shared by the Smiths · ${fmtDate("2019-03-12")} · Onset age unknown").assertExists()
        compose.onNodeWithText("Glaucoma").performScrollTo().performClick()
        compose.awaitText("Inheritance: Unknown")
        compose.onAllNodesWithText(maya).assertCountEquals(2)
    }
    /** #402: one code under two titles is one condition with one relative, and the detail names both. */
    @Test fun oneCodeUnderTwoTitlesIsOneCondition() {
        api.on("families/$FAMILY_ID/records", """[
            {"id":"r1","member_id":"mem-2","record_type":"condition","title":"Breast cancer","code_system":"icd10","code":"C50","is_hereditary":true},
            {"id":"r2","member_id":"mem-2","record_type":"condition","title":"Breast cancer (BRCA2 positive)","code_system":"icd10","code":"C50","is_hereditary":true,"body":"Tested 2020."}]""")
        open()
        compose.awaitText("1 relative")
        settle()
        compose.shows("1 hereditary condition in recorded history")
        compose.onNodeWithText("Breast cancer").performClick()
        compose.awaitText("Also recorded as Breast cancer (BRCA2 positive)")
        compose.onNodeWithText("Tested 2020.").assertExists()
    }
    /** Two codes under one title are two cards, and each opens its own relative's records. */
    @Test fun twoCodesUnderOneTitleOpenTheirOwnRelatives() {
        api.on("families/$FAMILY_ID/records", """[
            {"id":"r1","member_id":"mem-2","record_type":"condition","title":"Diabetes","is_hereditary":true,"body":"Alex the first."},
            {"id":"r2","member_id":"mem-2","record_type":"condition","title":"Diabetes","code_system":"icd10","code":"E10","is_hereditary":true},
            {"id":"r3","member_id":"mem-3","record_type":"condition","title":"Diabetes","is_hereditary":true,"body":"Alex the second."},
            {"id":"r4","member_id":"mem-3","record_type":"condition","title":"Diabetes","code_system":"icd10","code":"E11","is_hereditary":true}]""")
        open()
        compose.awaitText("Diabetes")
        settle()
        compose.shows("2 hereditary conditions in recorded history")
        compose.onAllNodesWithText("Diabetes").onFirst().performClick()
        compose.awaitText("Alex the first.")
        compose.onNodeWithText("Alex the second.").assertDoesNotExist()
    }
    /** Each failed read says so in its own section and never reads as an empty history. */
    @Test fun aFailedTreeIsItsOwnUnavailableSection() {
        api.on("families/$FAMILY_ID/tree", "{}", statusCode = 503)
        open()
        compose.awaitText("We can't tell you about the hereditary conditions in this family yet")
        compose.shows("We can't tell you about the family tree yet")
        compose.onNodeWithText("No conditions in the available records.").assertDoesNotExist()
    }
    @Test fun partialSourcesOfferRetryWithoutClaimingCompleteHistory() {
        api.on("families/$FAMILY_ID/records", "{}", statusCode = 503)
        open()
        compose.awaitText("We can't tell you about the hereditary conditions in this family yet")
        compose.onNodeWithText("No conditions in the available records.").assertDoesNotExist()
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
        // Each page starts on the last row of the one before.
        for (offset in 0..1996 step 499) {
            val count = if (offset == 1996) 5 else 500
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
