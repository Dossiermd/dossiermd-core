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

    private fun tapText(text: String) = compose.onNodeWithText(text).performClick()
    private val hypo = EpisodeOut("hypo", "mem-1", "2026-09-05T08:00:20Z", "2026-09-05T08:20:20Z", "hypo", 5,
        "Shaky after a run", mapOf("supplement_id" to "s-1"))
    private fun openHypo(large: Boolean = false) {
        api.on("$base/episodes", gson.toJson(listOf(hypo, earlier)))
        render(large)
        compose.onNodeWithText("Shaky after a run", substring = true).performScrollTo().performClick()
        compose.awaitText("Delete episode")
    }

    @Test fun aRowOpensItsDetailsAndNeverDeletes() {
        openHypo()
        compose.onNodeWithText("5/10 · Moderate").assertExists()
        compose.onNodeWithText("s-1", substring = true).assertDoesNotExist()
        compose.captureDialog("episode-detail-light")
        Assert.assertTrue(api.requests.none { it.startsWith("DELETE ") })
    }

    @Test fun detailsStayReachableEnlargedInTheDark() {
        openHypo(large = true)
        compose.onNodeWithText("Edit").assertIsDisplayed()
        compose.captureDialog("episode-detail-dark-large")
    }

    @Test fun glucoseAroundAHypoIsReadOnlyWhenAskedFor() {
        fun reads() = api.requests.count { it == "GET $base/measurements" }
        openHypo()
        compose.waitForIdle()
        val before = reads()
        compose.onNodeWithText("View glucose readings around this episode").performScrollTo().performClick()
        compose.awaitText("No glucose readings were recorded in this time.")
        Assert.assertEquals(before + 1, reads())
    }

    @Test fun anEditSendsOnlyWhatChangedAndNothingWhenNothingDid() {
        val path = "$base/episodes/hypo"
        api.onMethod(path, "PATCH", gson.toJson(earlier))
        fun patches() = api.requestBodies.filter { it.first == "PATCH" && it.second == path }.map { it.third }
        openHypo()
        tapText("Edit"); compose.awaitText("Save changes")
        compose.captureDialog("episode-edit-light")
        tapText("Save changes")
        compose.waitUntil(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(emptyList<String>(), patches())
        compose.onNodeWithText("Shaky after a run", substring = true).performScrollTo().performClick()
        compose.awaitText("Delete episode"); tapText("Edit"); compose.awaitText("Save changes")
        compose.onNodeWithText("Shaky after a run").performScrollTo().performTextClearance()
        tapText("Save changes")
        compose.waitUntil(20_000) { patches().isNotEmpty() }
        Assert.assertEquals(listOf("""{"notes":null}"""), patches())
    }

    @Test fun undoingAnEditAfterALostAnswerIsSentToo() {
        val path = "$base/episodes/hypo"
        api.onMethod(path, "PATCH", "{}", statusCode = 503)
        fun patches() = api.requestBodies.filter { it.first == "PATCH" && it.second == path }.map { it.third }
        openHypo()
        tapText("Edit"); compose.awaitText("Save changes")
        compose.onNodeWithText("Shaky after a run").performScrollTo().performTextClearance()
        tapText("Save changes")
        compose.waitUntil(20_000) { patches().size == 1 }
        compose.waitUntil(20_000) { compose.onAllNodes(hasText("Save changes") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextInput("Shaky after a run")
        api.onMethod(path, "PATCH", gson.toJson(earlier))
        tapText("Save changes")
        compose.waitUntil(20_000) { patches().size == 2 }
        Assert.assertEquals(listOf("""{"notes":null}""", """{"notes":"Shaky after a run"}"""), patches())
    }

    @Test fun aFilterWhoseKindIsGoneCanBeCleared() {
        api.onMethod("$base/episodes/hypo", "PATCH", gson.toJson(earlier))
        api.on("$base/episodes", gson.toJson(listOf(hypo, earlier)))
        render()
        compose.onAllNodesWithText("Hypo (low blood sugar)")[0].performScrollTo().performClick()
        compose.onNodeWithText("Shaky after a run", substring = true).performScrollTo().performClick()
        compose.awaitText("Delete episode"); tapText("Edit"); compose.awaitText("Save changes")
        api.on("$base/episodes", gson.toJson(listOf(earlier)))
        compose.onNode(hasText("Migraine") and hasAnyAncestor(isDialog())).performClick()
        tapText("Save changes")
        compose.waitUntil(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("All").performScrollTo().performClick()
        compose.awaitText("Migraine · 4/10")
    }

    @Test fun aViewerCanReadTheDetailsButNotChangeThem() {
        render(role = "viewer")
        compose.onNodeWithText("Migraine · 4/10").performScrollTo().performClick()
        compose.awaitText("Duration")
        compose.onNodeWithText("Edit").assertDoesNotExist()
        compose.onNodeWithText("Delete episode").assertDoesNotExist()
        tapText("Close")
        compose.onNode(isDialog()).assertDoesNotExist()
    }
}
