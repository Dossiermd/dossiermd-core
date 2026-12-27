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
class TreeAnnotationScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private var opened = ""
    private val history = """{"entries":[{"shared_id":"shared-father","owner_family_id":"other","source_member_id":"remote-father","source_member_name":"Alex","record_type":"condition","title":"Hypertension"},{"shared_id":"external","owner_family_id":"other","source_member_id":"remote-relative","source_member_name":"External relative","record_type":"condition","title":"Asthma"},{"shared_id":"unknown","record_type":"condition","title":"Reported family condition"}]}"""
    @Before fun setup() {
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert","is_self":true},{"id":"mem-2","display_name":"Alex"},{"id":"mem-3","display_name":"Maya"}]""")
            .on("$base/tree", """{"root_member_id":"mem-1","nodes":[{"id":"mem-1","display_name":"Robert","is_self":true,"degree":0,"generation":0,"relation":"You"},{"id":"mem-2","display_name":"Alex","degree":1,"generation":-1,"relation":"Father"},{"id":"mem-3","display_name":"Maya","generation":0,"relation":"Partner"}],"edges":[{"from_member_id":"mem-2","to_member_id":"mem-1","relation_type":"parent"},{"from_member_id":"mem-1","to_member_id":"mem-3","relation_type":"partner"}]}""")
            .on("$base/tree/connected", """{"root_logical_id":"self","units":[{"family_id":"$FAMILY_ID","name":"Home family"},{"family_id":"other","name":"Other family"}],"nodes":[{"logical_id":"self","display_name":"Robert","degree":0,"generation":0,"relation":"You","representations":[{"family_id":"$FAMILY_ID","member_id":"mem-1"}]},{"logical_id":"father","display_name":"Alex","degree":1,"generation":-1,"relation":"Father","representations":[{"family_id":"$FAMILY_ID","member_id":"mem-2"},{"family_id":"other","member_id":"remote-father"}]},{"logical_id":"partner","display_name":"Maya","generation":0,"relation":"Partner","representations":[{"family_id":"$FAMILY_ID","member_id":"mem-3"}]},{"logical_id":"external","display_name":"External relative","degree":2,"generation":-1,"relation":"Uncle","representations":[{"family_id":"other","member_id":"remote-relative"}]}],"edges":[]}""")
            .on("$base/records", """[{"id":"self-record","member_id":"mem-1","record_type":"condition","title":"Type 2 diabetes","is_hereditary":true},{"id":"father-record","member_id":"mem-2","record_type":"condition","title":"Hypertension","is_hereditary":true},{"id":"partner-record","member_id":"mem-3","record_type":"condition","title":"Asthma","is_hereditary":true}]""")
            .on("$base/family-history", history)
    }
    @After fun close() { api.stop() }
    private fun render(theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, enabled: Boolean = true) {
        val vm = testViewModel(api.repository())
        val session = testSession(onboarding = mapOf("people" to "done")).copy(featureFlags = mapOf("family_history" to enabled))
        compose.renderScreen(theme = theme, fontScale = scale) { TreeScreen(vm, session) { opened = it } }
        compose.awaitText("Robert (you)")
    }
    @Test fun referenceGraphPlacesViewControlBesideHeadingAndUsesCompactRecordedDots() {
        render()
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("2 generations · 3 hereditary flags", substring = false).fetchSemanticsNodes().size == 1
        }
        val title = compose.onNodeWithText("Family tree", useUnmergedTree = true).fetchSemanticsNode().boundsInRoot
        val graph = compose.onNodeWithText("Graph").fetchSemanticsNode().boundsInRoot
        Assert.assertTrue("View control must be in the trailing header area", graph.left >= title.right)
        val dots = compose.onAllNodesWithContentDescription("Recorded hereditary flag", useUnmergedTree = true).fetchSemanticsNodes()
        Assert.assertEquals(3, dots.size)
        val name = compose.onNodeWithText("Robert (you)", useUnmergedTree = true).fetchSemanticsNode().boundsInRoot
        Assert.assertTrue("Status dots should not consume avatar-sized space", dots.all { it.boundsInRoot.width < name.height })
        compose.capture("tree-reference-header-status-light")
        compose.onNodeWithText("Robert (you)").performClick()
        Assert.assertEquals("mem-1", opened)
    }
    @Test fun enlargedReferenceHeaderKeepsViewsAndAttributedFlagsReachable() {
        render(theme = ThemeMode.DARK, scale = 2f)
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("2 generations · 3 hereditary flags", substring = false).fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithText("Graph").assertIsDisplayed()
        compose.onNodeWithText("List").assertIsDisplayed()
        compose.onNodeWithText("Connected").assertIsDisplayed()
        compose.onNodeWithText("Fit to screen").performClick()
        compose.onAllNodesWithContentDescription("Recorded hereditary flag", useUnmergedTree = true).assertCountEquals(3)
        compose.capture("tree-reference-header-status-dark-large")
        compose.onNodeWithText("List").performClick()
        compose.onAllNodesWithText("1 hereditary").assertCountEquals(3)
        compose.onNodeWithText("Maya").performScrollTo().performClick()
        Assert.assertEquals("mem-3", opened)
    }
    @Test fun lightGraphUsesActualCountsRelationsAndLocalNavigation() {
        render()
        compose.awaitText("3 hereditary flags")
        compose.awaitText("2 hereditary flags without")
        compose.capture("tree-annotated-graph")
        compose.shows("Father"); compose.shows("Partner")
        compose.onNodeWithText("Robert (you)").performClick()
        Assert.assertEquals("mem-1", opened)
        Assert.assertTrue(api.requests.none { it.startsWith("GET families/other/") })
    }
    @Test fun darkListRetainsPartnerOwnFlagAndSharedDedup() {
        render(ThemeMode.DARK)
        compose.waitUntil(timeoutMillis = 20_000) {
            compose.onAllNodesWithText("2 generations · 3 hereditary flags", substring = false)
                .fetchSemanticsNodes().size == 1
        }
        // The substring "3 hereditary flags" also occurs in the transient unmatched-history
        // message before connected identities and local records arrive. Wait for the resolved
        // projection and its actual list badges, rather than capturing that partial state.
        compose.awaitText("2 hereditary flags without")
        compose.onNodeWithText("List").performClick()
        compose.waitUntil(timeoutMillis = 20_000) {
            compose.onAllNodesWithText("1 hereditary", substring = false).fetchSemanticsNodes().size == 3
        }
        compose.onAllNodesWithText("1 hereditary").assertCountEquals(3)
        compose.onNodeWithText("Checking hereditary flags…", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Connected").assertExists()
        compose.capture("tree-annotated-list-dark")
        compose.onNodeWithText("Maya").performScrollTo().performClick()
        Assert.assertEquals("mem-3", opened)
    }
    @Test fun connectedGraphAndListMatchByRepresentationsAndDoNotOpenOtherFamily() {
        render()
        compose.awaitText("3 hereditary flags")
        compose.onNodeWithText("Connected").performClick()
        compose.awaitText("4 hereditary flags")
        compose.onNodeWithText("Fit to screen").performClick()
        compose.capture("tree-annotated-connected")
        compose.onAllNodesWithText("List").onLast().performClick()
        compose.capture("tree-annotated-connected-list")
        compose.onNodeWithText("External relative").performScrollTo().performClick()
        Assert.assertEquals("", opened)
        compose.onNodeWithText("Alex").performScrollTo().performClick()
        Assert.assertEquals("mem-2", opened)
    }
    @Test fun enlargedGraphKeepsFlagAndRelationshipReadableAndFitWorks() {
        render(scale = 2f)
        compose.awaitText("3 hereditary flags")
        compose.capture("tree-annotated-large-text")
        compose.onNodeWithText("Fit to screen").performClick()
        compose.onNodeWithText("Actual size").assertExists()
        compose.capture("tree-annotated-large-fit")
    }
    @Test fun failedClinicalSourceShowsIncompleteAndRetries() {
        api.on("$base/records", "{}", 503)
        render()
        compose.awaitText("recorded flags · incomplete")
        compose.onNodeWithText("No recorded flags").assertDoesNotExist()
        compose.capture("tree-annotations-incomplete")
        api.on("$base/records", "[]")
        compose.onNodeWithText("Retry hereditary records").performClick()
        compose.awaitText("1 hereditary flag")
        compose.onNodeWithText("Retry hereditary records").assertDoesNotExist()
    }
    @Test fun hiddenHistoryDoesNotFetchOrDisplayClinicalAnnotations() {
        render(enabled = false)
        compose.onNodeWithText("Hereditary flag").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.endsWith("/records") || it.endsWith("/family-history") })
    }
    @Test fun recordsBeyondDefaultCapAreIncludedByExplicitPaging() = kotlinx.coroutines.runBlocking {
        // Each page starts on the last row of the one before.
        for (offset in 0..1996 step 499) {
            val count = if (offset == 1996) 5 else 500
            val page = (offset until offset + count).joinToString(",", "[", "]") { index ->
                """{"id":"record-$index","member_id":"mem-1","record_type":"condition","title":"Condition $index","is_hereditary":true}"""
            }
            api.onQuery("$base/records", mapOf("offset" to offset.toString(), "limit" to "500"), page)
        }
        val records = readFamilyRecords(api.repository(), FAMILY_ID)
        Assert.assertEquals(2001, records.size)
        Assert.assertEquals("record-2000", records.last().id)
        Assert.assertEquals(5, api.requestUrls.count { it.contains("/records?") })
    }

}
