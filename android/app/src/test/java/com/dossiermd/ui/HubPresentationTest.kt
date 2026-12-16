package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// Rendered capability regressions and actual panel/editor-state cases.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HubPresentationTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Maya Ellison","is_self":true}""")
            .on("$base/records", "[]").on("$base/members/mem-1/hubs", "[]").on("$base/usage", "{}")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }
    @Test fun emptyAdherenceExplainsTheMissingSchedule() {
        compose.renderScreen {
            HubAdherenceBody(emptyList(), emptyList(), com.dossiermd.data.ResolvedWindow(
                start = "2026-10-01T00:00:00Z", end = "2026-10-16T12:00:00Z",
            ), "UTC")
        }
        compose.onNodeWithText("No schedule to measure against").assertExists()
        compose.onNodeWithText("Nothing on the regimen in this window.").assertDoesNotExist()
    }
    private fun session(role: String = "owner", hidden: List<String> = emptyList(), flags: Map<String, Boolean> = mapOf("hub_builder" to true, "condition_hubs" to true)): Session {
        val s = testSession(role = role)
        return s.copy(me = s.me.copy(hidden_features = hidden), featureFlags = flags)
    }
    @Test fun personCardHonorsSelfHiddenBuilder() {
        val current = mutableStateOf(session(hidden = listOf("hub_builder")))
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 1800) {
            PersonScreen(vm, current.value, "mem-1", {}, today = java.time.LocalDate.of(2026, 10, 16))
        }
        compose.awaitText("Profile")
        compose.onNodeWithText("Profile").performClick()
        compose.awaitText("No hubs for Maya Ellison yet. Add a supported ongoing condition to see its dashboard.")
        compose.onNodeWithText("New hub").assertDoesNotExist()
        compose.onNodeWithText("Start from a condition template or build your own dashboard.").assertDoesNotExist()
        compose.onNodeWithText("All hubs").assertExists()
        Assert.assertFalse(api.requests.any { it.contains("/hub-templates") || it.startsWith("POST ") })
        compose.runOnIdle { current.value = session() }
        compose.awaitText("No hubs for Maya Ellison yet. Start from a condition template or build your own dashboard.")
        compose.onNodeWithText("New hub").assertExists()
        compose.runOnIdle { current.value = session(role = "viewer") }
        // The read identity includes capability scope: the protected person subtree remounts.
        compose.awaitText("Profile")
        compose.onNodeWithText("New hub").assertDoesNotExist()
        compose.onNodeWithText("Profile").performClick()
        compose.awaitText("No hubs for Maya Ellison yet.")
        compose.onNodeWithText("New hub").assertDoesNotExist()
        compose.onNodeWithText("All hubs").assertExists()
    }
    @Test fun indexUsesResolvedComposedCapabilityAndPreservesViewerNavigation() {
        val current = mutableStateOf(session(flags = emptyMap()))
        val repo = api.repository()
        val opened = mutableListOf<String>()
        compose.renderScreen { HubsScreen(repo, current.value, onOpenHub = { opened.add(it) }) }
        compose.awaitText("Dashboards for your recorded conditions, with related readings, results and documents.")
        compose.onNodeWithText("New hub").assertDoesNotExist()
        compose.runOnIdle { current.value = session() }
        compose.awaitText("Start from a condition template or build your own dashboard.")
        Assert.assertTrue(compose.onAllNodesWithText("New hub").fetchSemanticsNodes().isNotEmpty())
        api.on("$base/members/mem-1/hubs", """[{"id":"saved","member_id":"mem-1","title":"Saved dashboard","tile_count":1}]""")
        compose.runOnIdle { current.value = session(role = "viewer") }
        compose.awaitText("Saved dashboard")
        compose.onNodeWithText("New hub").assertDoesNotExist()
        compose.onNodeWithText("Saved dashboard").performClick()
        Assert.assertEquals(listOf("saved"), opened)
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
}
