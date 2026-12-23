package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AssessmentDailyReadStateTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/questionnaire-catalog", """{"questionnaires":[],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic emergency guidance."}}""")
        api.on("$base/assessments", "[]")
        api.on("$base/events", "[]")
        api.on("$base/measurements", "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    private fun open(scale: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(fontScale = scale, theme = if(scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            AssessmentsScreen(repo, testSession(), todayDate = LocalDate.of(2026,9,8))
        }
        compose.awaitText("No assessments yet")
    }
    @Test fun failedDailyReadIsUnavailableAndRetryRestoresActualRatings() = failedRead(1f)
    @Test fun failedDailyReadAtDoubleTextKeepsRetryReachable() = failedRead(2f)
    private fun failedRead(scale: Float) {
        api.on("$base/measurements", "{}", 503)
        open(scale)
        compose.awaitText("Daily ratings are unavailable. Try again.")
        compose.onNodeWithText("Mood · not yet").assertDoesNotExist()
        compose.onNodeWithText("Mood · unavailable").assertExists()
        compose.onNodeWithText("Rate Mood").assertIsNotEnabled()
        compose.onNodeWithText("Retry daily ratings").performScrollTo().assertIsDisplayed()
        compose.waitForIdle()
        compose.capture(if(scale > 1f) "assessment-daily-read-error-large" else "assessment-daily-read-error")
        api.on("$base/measurements", """[{"id":"m1","member_id":"mem-1","metric_type":"other","custom_metric":"mood","unit":"","value":7,"measured_at":"2026-09-08T12:00:00Z","source":"manual"}]""")
        compose.onNodeWithText("Retry daily ratings").performClick()
        compose.awaitText("Mood · 7/10")
        compose.onNodeWithText("Rate Mood").assertIsEnabled()
        compose.onNodeWithText("Stress · not yet").assertExists()
        compose.onNodeWithText("Retry daily ratings").assertDoesNotExist()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    private fun rating(id: String, member: String, value: Int) =
        """{"id":"$id","member_id":"$member","metric_type":"other","custom_metric":"mood","unit":"","value":$value,"measured_at":"2026-09-08T12:00:00Z","source":"manual"}"""

    private fun chooseEight() {
        compose.onNodeWithText("Rate Mood").performClick()
        val eight = compose.onNode(hasText("8", substring=false) and hasClickAction())
        compose.waitUntil(20_000) { runCatching { eight.assertIsEnabled(); true }.getOrDefault(false) }
        eight.performScrollTo().assertIsDisplayed().performClick()
    }

    @Test fun acknowledgedPatchValueSurvivesFailedRefreshAndRetryDoesNotWriteAgain() {
        api.on("$base/measurements", "[${rating("m1", "mem-1", 7)}]")
        open(2f)
        compose.awaitText("Mood · 7/10")
        api.onMethod("$base/measurements/m1", "PATCH", rating("m1", "mem-1", 8), 200)
        api.on("$base/measurements", "{}", 503)
        chooseEight()
        compose.awaitText("Daily ratings are unavailable. Try again.")
        compose.onNodeWithText("Mood · 8/10").assertExists()
        compose.onNodeWithText("Saved — refreshing before another edit").assertExists()
        compose.onNode(hasText("Close Mood rating", substring=false) and hasClickAction()).assertIsNotEnabled()
        compose.onNode(hasText("8", substring=false) and hasClickAction()).assertIsSelected().assertIsNotEnabled()
        compose.onNodeWithText("Retry daily ratings").performScrollTo().performClick()
        compose.awaitText("Daily ratings are unavailable. Try again.")
        compose.onNodeWithText("Mood · 8/10").assertExists()
        api.on("$base/measurements", "[${rating("m1", "mem-1", 8)}]")
        compose.onNodeWithText("Retry daily ratings").performClick()
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Saved — refreshing before another edit").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Mood · 8/10").assertExists()
        Assert.assertEquals(listOf("PATCH $base/measurements/m1"), api.requests.filter { !it.startsWith("GET ") })
    }

    @Test fun accountSwitchDisposesPendingRatingBeforeNewAccountReads() = switchIdentity(false)
    @Test fun personSwitchDisposesPendingRatingBeforeNewPersonReads() = switchIdentity(true)
    private fun switchIdentity(personSwitch: Boolean) {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya"},{"id":"mem-2","display_name":"Robert"}]""")
        api.on("$base/measurements", "[${rating("m1", "mem-1", 7)}]")
        val account = androidx.compose.runtime.mutableStateOf(testSession())
        val member = androidx.compose.runtime.mutableStateOf("mem-1")
        val repo = api.repository()
        compose.renderScreen {
            AssessmentsScreen(repo, account.value, preselectMemberId=member.value, todayDate=LocalDate.of(2026,9,8))
        }
        compose.awaitText("Mood · 7/10")
        api.onMethod("$base/measurements/m1", "PATCH", rating("m1", "mem-1", 8), 200, 1_200)
        chooseEight()
        compose.waitUntil(20_000) { api.requests.contains("PATCH $base/measurements/m1") }
        val nextMember = if (personSwitch) "mem-2" else "mem-1"
        // Resolve the new read after the old write's response delay: its completion must
        // not resurrect the prior editor/value or trigger writes for the new identity.
        api.on("$base/measurements", "[${rating("m2", nextMember, 2)}]", bodyDelayMs=1_600)
        val memberReads = api.requests.count { it == "GET $base/members" }
        compose.runOnIdle {
            if (personSwitch) member.value = nextMember
            else account.value = account.value.copy(me=account.value.me.copy(id="other-synthetic-account"))
        }
        compose.onNodeWithText("Mood · 7/10").assertDoesNotExist()
        compose.onNodeWithText("Mood · 8/10").assertDoesNotExist()
        compose.awaitText("Mood · 2/10")
        compose.onNodeWithText("Close Mood rating").assertDoesNotExist()
        compose.onNodeWithText("Rate Mood").assertIsEnabled()
        Assert.assertTrue(api.requests.count { it == "GET $base/members" } > memberReads)
        compose.onNodeWithText("Rate Mood").performClick()
        compose.onNode(hasText("2", substring=false) and hasClickAction()).assertIsSelected()
        Assert.assertEquals(listOf("PATCH $base/measurements/m1"), api.requests.filter { !it.startsWith("GET ") })
    }

}
