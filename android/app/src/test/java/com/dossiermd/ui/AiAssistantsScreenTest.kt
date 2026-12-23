package com.dossiermd.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isEnabled
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Settings → AI assistants. TWIN: web pages/AiAssistantsPage.test.tsx. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AiAssistantsScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val flags = TEST_FEATURE_FLAGS + ("mcp_connector" to true)
    private val endpoint = "https://dossiermd.example.org/api/v1/mcp"
    private val overview = """{"available":true,"endpoint_url":"$endpoint","grants":[
      {"id":"g1","family_id":"$FAMILY_ID","family_name":"Ellison household","name":"Claude","client_name":"Claude",
       "redirect_host":"claude.ai","scope":"write","kind":"oauth","created_at":"2026-11-01T10:00:00Z","last_used_at":null,"expires_at":null},
      {"id":"g2","family_id":"$FAMILY_ID","family_name":"Ellison household","name":"Laptop","client_name":null,
       "redirect_host":null,"scope":"read","kind":"connector","created_at":"2026-11-01T10:00:00Z","last_used_at":null,"expires_at":"2027-01-30T10:00:00Z"}
    ]}"""
    private val minted = """{"token":"dmc_secret123","grant":{"id":"g3","family_id":"$FAMILY_ID","family_name":"Ellison household",
      "name":"My laptop","client_name":null,"redirect_host":null,"scope":"read","kind":"connector",
      "created_at":"2026-11-13T10:00:00Z","last_used_at":null,"expires_at":"2027-02-11T10:00:00Z"}}"""

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().onMethod("me/mcp", "GET", overview)
    }
    @After fun teardown() { api.stop(); OfflineState.markOnline() }

    @Test fun theRouteAndEntryAreGatedOnTheOperatorFlagButHelpIsNot() {
        assertEquals("mcp_connector", routeGateFlag(Dest.AiAssistants.route))
        // Help keeps the article visible with the feature off, like web (no FLAG_BY_ROUTE entry).
        assertNull(featureFlagForRoute(Dest.AiAssistants.route))
        assertEquals(MORE_ROUTE, tabOwning(Dest.AiAssistants.route))
    }

    @Test fun flagOffRendersNothingAndReadsNothing() {
        compose.renderScreen { AiAssistantsScreen(api.repository(), testSession(featureFlags = TEST_FEATURE_FLAGS)) }
        compose.waitForIdle()
        assertEquals(0, compose.countOf(AI_ASSISTANTS_TITLE))
        assertFalse(api.requests.contains("GET me/mcp"))
    }

    @Test fun grantsShowTheirNameHostAndANamedDisconnectThatConfirmsFirst() {
        api.onMethod("me/mcp/grants/g1", "DELETE", "", 204)
        compose.renderScreen { AiAssistantsScreen(api.repository(), testSession(featureFlags = flags)) }
        compose.awaitText("Laptop")
        compose.onNodeWithText("Data goes to claude.ai").assertIsDisplayed()
        compose.onNodeWithText(ENDPOINT_LABEL).assertIsDisplayed()
        compose.onNodeWithContentDescription("Disconnect Laptop").assertExists()
        compose.onNodeWithContentDescription("Disconnect Claude, signed in", substring = true).performScrollTo().performClick()
        assertFalse(api.requests.contains("DELETE me/mcp/grants/g1"))
        compose.onNodeWithText("Disconnect “Claude”?").assertIsDisplayed()
        compose.onNodeWithText(DISCONNECT_DESCRIPTION, substring = true).assertIsDisplayed()
        compose.inDialog(DISCONNECT).performClick()
        compose.waitUntil(5_000) { api.requests.contains("DELETE me/mcp/grants/g1") }
        compose.awaitText(DISCONNECTED)
        // The status clears when the next Disconnect is tapped, so a second success re-announces.
        compose.onNodeWithContentDescription("Disconnect Laptop").performScrollTo().performClick()
        compose.waitForIdle()
        assertEquals(0, compose.onAllNodes(hasText(DISCONNECTED)).fetchSemanticsNodes().size)
    }

    @Test fun anOwnerMintsThroughTheSharingStepUpAndSeesTheTokenOnceUntilDone() {
        api.onMethod("me/mcp/tokens", "POST", minted, 201)
        var shown by mutableStateOf(true)
        compose.renderScreen { if (shown) AiAssistantsScreen(api.repository(), testSession(featureFlags = flags)) }
        compose.awaitText("Laptop")
        compose.onNodeWithText(CREATE_TOKEN).performScrollTo().performClick()
        compose.awaitText(CREATE_TOKEN_DESCRIPTION)
        // No container repeats a visible label as its content description.
        assertEquals(0, compose.onAllNodesWithContentDescription(EXPIRY_LABEL).fetchSemanticsNodes().size)
        assertEquals(0, compose.onAllNodesWithContentDescription(ACCESS_LABEL).fetchSemanticsNodes().size)
        compose.inDialog("Read and add entries").assertIsDisplayed()
        compose.onNode(hasSetTextAction()).performTextInput("My laptop")
        compose.onNodeWithText(CREATE_TOKEN_SUBMIT).performClick()
        compose.awaitText(TOKEN_ONCE_TITLE)
        compose.awaitText("dmc_secret123")
        assertTrue(compose.countOf(claudeCodeCommand(endpoint, "dmc_secret123")!!) > 0)
        compose.onNodeWithContentDescription("Copy $CLAUDE_DESKTOP_LABEL").assertExists()
        val body = JsonParser.parseString(api.requestBodies.single { it.first == "POST" && it.second == "me/mcp/tokens" }.third).asJsonObject
        assertEquals("read", body["scope"].asString)
        assertEquals("90d", body["expires_in"].asString)
        assertEquals("My laptop", body["name"].asString)
        assertEquals(FAMILY_ID, body["family_id"].asString)
        compose.onNodeWithText(TOKEN_DONE).performClick()
        compose.waitForIdle()
        assertEquals(0, compose.countOf("dmc_secret123"))
        // Leaving the screen drops every holder too.
        compose.runOnIdle { shown = false }
        compose.waitForIdle()
        assertEquals(0, compose.countOf("dmc_secret123"))
    }

    @Test fun aRetryOfOneFormKeepsItsKeyAndTheNextFormHasANewOne() {
        api.onMethod("me/mcp/tokens", "POST", minted, 201).loseResponses("me/mcp/tokens")
        compose.renderScreen { AiAssistantsScreen(api.repository(), testSession(featureFlags = flags)) }
        compose.awaitText("Laptop")
        compose.onNodeWithText(CREATE_TOKEN).performScrollTo().performClick()
        compose.onNode(hasSetTextAction()).performTextInput("My laptop")
        compose.onNodeWithText(CREATE_TOKEN_SUBMIT).performClick()
        compose.waitUntil(5_000) { api.createKeys("me/mcp/tokens").size == 1 }
        compose.waitForIdle()
        OfflineState.markOnline()
        compose.waitUntil(5_000) { compose.onAllNodes(hasText(CREATE_TOKEN_SUBMIT) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(CREATE_TOKEN_SUBMIT).performClick()
        compose.awaitText(TOKEN_ONCE_TITLE)
        val first = api.assertOneCreateKey("me/mcp/tokens")
        compose.onNodeWithText(TOKEN_DONE).performClick()
        compose.onNodeWithText(CREATE_TOKEN).performScrollTo().performClick()
        compose.onNode(hasSetTextAction()).performTextInput("My laptop")
        compose.onNodeWithText(CREATE_TOKEN_SUBMIT).performClick()
        compose.waitUntil(5_000) { api.createKeys("me/mcp/tokens").size == 3 }
        assertNotEquals(first, api.createKeys("me/mcp/tokens").last())
    }

    @Test fun aViewerCanOnlyMintReadOnlyAndIsToldWhy() {
        api.onMethod("me/mcp/tokens", "POST", minted, 201)
        compose.renderScreen { AiAssistantsScreen(api.repository(), testSession(role = "viewer", featureFlags = flags)) }
        compose.awaitText("Laptop")
        // A viewer still sees and may disconnect grants.
        compose.onNodeWithContentDescription("Disconnect Laptop").assertExists()
        compose.onNodeWithText(CREATE_TOKEN).performScrollTo().performClick()
        compose.awaitText(VIEWER_READ_ONLY_NOTE)
        assertEquals(0, compose.onAllNodes(hasText("Read and add entries") and hasAnyAncestor(isDialog())).fetchSemanticsNodes().size)
    }

    @Test fun aMintForAFamilyThatCannotConnectSaysWhichFamily() {
        api.onMethod("me/mcp/tokens", "POST", """{"detail":"feature not available"}""", 404)
        compose.renderScreen { AiAssistantsScreen(api.repository(), testSession(featureFlags = flags)) }
        compose.awaitText("Laptop")
        compose.onNodeWithText(CREATE_TOKEN).performScrollTo().performClick()
        compose.onNode(hasSetTextAction()).performTextInput("My laptop")
        compose.onNodeWithText(CREATE_TOKEN_SUBMIT).performClick()
        compose.awaitText(CREATE_TOKEN_FAMILY_UNAVAILABLE)
    }

    @Test fun clearAllDropsALiveToken() {
        val state = McpTokenState()
        val op = state.begin("owner")
        assertTrue(state.publish("owner", op, "dmc_x"))
        McpTokenState.clearAll()
        assertNull(state.minted)
        assertFalse(state.publish("owner", op, "dmc_x"))
    }

    private fun androidx.compose.ui.test.junit4.ComposeContentTestRule.inDialog(text: String) =
        onNode(hasText(text) and hasAnyAncestor(isDialog()))
}
