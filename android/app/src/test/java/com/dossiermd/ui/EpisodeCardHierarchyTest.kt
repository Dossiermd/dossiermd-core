package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.EpisodeOut
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class EpisodeCardHierarchyTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val ongoing = EpisodeOut("active", "mem-1", "2026-09-06T08:00:00Z", kind = "migraine", severity = 6)
    private val earlier = EpisodeOut("past", "mem-1", "2026-09-01T08:00:00Z", "2026-09-01T11:00:00Z", "migraine", 4)
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","user_id":"user-1"}]""")
            .on("$base/episodes", gson.toJson(listOf(ongoing, earlier)))
            .on("$base/sleep-entries", "[]")
            .on("$base/measurements", "[]")
    }
    @After fun close() { api.stop(); ActivePerson.memberId = null }
    private fun render(large: Boolean = false, role: String = "owner") {
        val repo = api.repository()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            EpisodesScreen(repo, testSession(role = role), todayDate = LocalDate.of(2026, 9, 6))
        }
        compose.awaitText("2 scored episodes")
    }
    @Test fun ongoingAndSeverityShareOneCard() = capture(false)
    @Test fun enlargedOngoingKeepsEndActionAndSeverityReachable() = capture(true)
    private fun capture(large: Boolean) {
        render(large)
        compose.onNode(hasText("2 scored episodes", substring = true) and hasAnyAncestor(hasTestTag("episodes-ongoing-card")))
            .assertExists()
        compose.onNodeWithText("End now").performScrollTo().assertIsDisplayed().assertIsEnabled()
        val action = compose.onNodeWithText("End now").getUnclippedBoundsInRoot()
        val card = compose.onNodeWithTag("episodes-ongoing-card").getUnclippedBoundsInRoot()
        Assert.assertTrue(action.left >= card.left && action.right <= card.right)
        compose.waitForIdle()
        compose.capture(if (large) "episodes-ongoing-group-dark-large" else "episodes-ongoing-group-light")
    }
    @Test fun historyOnlyRetainsSeverityWithoutAnOngoingCard() {
        api.on("$base/episodes", gson.toJson(listOf(ongoing.copy(ended_at = "2026-09-06T09:00:00Z"), earlier)))
        render()
        compose.onNodeWithTag("episodes-ongoing-card").assertDoesNotExist()
        compose.onNodeWithText("End now").assertDoesNotExist()
        compose.onNodeWithText("2 scored episodes", substring = true).assertExists()
    }
    @Test fun failedEndPreservesGroupAndEnabledAction() {
        api.onMethod("$base/episodes/active", "PATCH", "{}", statusCode = 503)
        render()
        compose.onNodeWithText("End now").performClick()
        compose.awaitText("Could not end episode.")
        compose.onNodeWithText("End now").assertIsEnabled()
        compose.onNode(hasText("2 scored episodes", substring = true) and hasAnyAncestor(hasTestTag("episodes-ongoing-card")))
            .assertExists()
        Assert.assertEquals(1, api.requestBodies.count { it.first == "PATCH" && it.second == "$base/episodes/active" })
    }
    @Test fun viewerRetainsGroupingWithoutWriteActions() {
        render(role = "viewer")
        compose.onNodeWithTag("episodes-ongoing-card").assertExists()
        compose.onNodeWithText("End now").assertDoesNotExist()
        compose.onNodeWithText("Log episode").assertDoesNotExist()
        Assert.assertFalse(api.requests.any { it.startsWith("PATCH ") })
    }
}
