package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PullToRefreshPolicyTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
    }

    @After fun teardown() {
        ActivePerson.memberId = null
        api.stop()
    }

    @Test fun integrationsInitialFailuresAreContextualAndNeverEmpty() {
        integrationFixtures(sourceBody = "{}", sourceCode = 503, integrationBody = "{}", integrationCode = 503)

        renderIntegrations()

        compose.awaitText("Registered sources could not be loaded")
        compose.awaitText("Connections could not be loaded")
        compose.shows("This check did not remove any readings or sources.")
        compose.shows("This check did not connect or disconnect anything.")
        compose.onNodeWithText("No registered sources for this person.").assertDoesNotExist()
        compose.onNodeWithText("No integrations connected yet.").assertDoesNotExist()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(2)
        assertGetCount("$base/health-sources", 1)
        assertGetCount("$base/integrations", 1)
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    @Test fun integrationsFailedPullKeepsBothSlicesAndRetriesOnlyTheStaleSlice() {
        integrationFixtures()
        renderIntegrations()
        compose.awaitText("Pixel 9 · Health Connect")
        compose.awaitText("Oura · Maya Ellison")

        api.on("$base/health-sources", "{}", statusCode = 503, bodyDelayMs = 150)
        api.on("$base/integrations", integration("fitbit", "Maya Ellison"), bodyDelayMs = 1_200)
        pullDown()
        awaitGetCount("$base/health-sources", 2)
        awaitGetCount("$base/integrations", 2)

        // A refresh revision must not replace either last-good slice with loading/empty UI.
        compose.onNodeWithText("Pixel 9 · Health Connect").assertExists()
        compose.onNodeWithText("Oura · Maya Ellison").assertExists()
        compose.awaitText("Showing integration details from")
        assertAllowedPull()
        assertPullState("Refreshing")
        compose.awaitText("Fitbit · Maya Ellison")
        assertPullState("Pull to refresh")
        compose.onNodeWithText("Pixel 9 · Health Connect").assertExists()
        compose.onNodeWithText("Oura · Maya Ellison").assertDoesNotExist()
        compose.onAllNodesWithText("Retry", substring = false).assertCountEquals(1)
        compose.onNodeWithText("Connect apps and devices").performScrollTo()
        compose.onNodeWithText("Showing integration details from", substring = true).assertIsDisplayed()

        api.on("$base/health-sources", source("Garmin Connect"))
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Garmin Connect")
        assertGetCount("$base/health-sources", 3)
        assertGetCount("$base/integrations", 2)
        assertGetCount("$base/members", 1)
        compose.onNodeWithText("Showing integration details from", substring = true).assertDoesNotExist()
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    @Test fun sharingInitialFailureIsContextualAndNeverEmpty() {
        api.strict().withFamilyAccess().on("$base/shares/overview", "{}", statusCode = 503)

        compose.renderScreen { SharingScreen(api.repository(), testSession()) }

        compose.awaitText("Shared access could not be loaded")
        compose.shows("This check did not create or revoke access.")
        compose.onNodeWithText("No active public links.").assertDoesNotExist()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        assertGetCount("$base/shares/overview", 1)
        assertGetCount("$base/sharing-policy", 0)
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    @Test fun sharingPullAggregatesOpenPolicyAndRetriesOnlyStaleOverview() {
        api.strict().withFamilyAccess()
            .on("$base/shares/overview", sharesOverview("Cardiology report"))
            .on("$base/sharing-policy", sharingPolicy(enabled = false))
        // Tall enough that the policy toggle stays on screen below the access inventory.
        compose.renderScreen(heightDp = 1_800) { SharingScreen(api.repository(), testSession()) }
        compose.awaitText("Cardiology report")
        compose.onNodeWithText("Automatic family sharing", substring = false).performClick()
        compose.awaitText("Auto-share hereditary records")
        compose.onNodeWithContentDescription("Auto-share hereditary records").assertIsOff()

        api.on("$base/shares/overview", "{}", statusCode = 503, bodyDelayMs = 150)
        api.on("$base/sharing-policy", sharingPolicy(enabled = true), bodyDelayMs = 1_200)
        pullDown()
        awaitGetCount("$base/shares/overview", 2)
        awaitGetCount("$base/sharing-policy", 2)

        compose.onNodeWithText("Cardiology report").assertExists()
        compose.awaitText("Showing shared access from")
        assertAllowedPull()
        assertPullState("Refreshing")
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasContentDescription("Auto-share hereditary records") and isOn())
                .fetchSemanticsNodes().size == 1
        }
        assertPullState("Pull to refresh")
        compose.onAllNodesWithText("Retry", substring = false).assertCountEquals(1)

        api.on("$base/shares/overview", sharesOverview("Updated discharge summary"))
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Updated discharge summary")
        assertGetCount("$base/shares/overview", 3)
        assertGetCount("$base/sharing-policy", 2)
        compose.onNodeWithText("Showing shared access from", substring = true).assertDoesNotExist()

        compose.onNodeWithText("Hide automatic sharing", substring = false).performScrollTo().performClick()
        api.on("$base/shares/overview", sharesOverview("Closed-policy refresh"))
        pullDown()
        awaitGetCount("$base/shares/overview", 4)
        compose.awaitText("Closed-policy refresh")
        assertGetCount("$base/sharing-policy", 2)
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    @Test fun importInitialSourceFailureIsContextualAndNeverZeroSources() {
        importFixtures(sourceBody = "{}", sourceCode = 503)

        renderImport()

        compose.awaitText("Registered sources could not be loaded")
        compose.shows("This check did not remove any readings or sources.")
        compose.onNodeWithText("0 sources for Robert Ellison", substring = true).assertDoesNotExist()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        compose.settleFakeApi() // the roster may still be on its way
        assertGetCount("$base/health-sources", 1)
        assertGetCount("$base/members", 1)
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    @Test fun importPullRetainsSourcesAndDoesNotRefetchMembers() {
        importFixtures()
        renderImport()
        compose.awaitText("Registered sources")
        compose.onNodeWithText("Registered sources", substring = false).performClick()
        compose.awaitText("Pixel 9 · Health Connect")

        api.on("$base/health-sources", "{}", statusCode = 503, bodyDelayMs = 200)
        pullDown()
        awaitGetCount("$base/health-sources", 2)
        compose.onNodeWithText("Pixel 9 · Health Connect").assertExists()
        compose.awaitText("Showing registered sources from")
        assertAllowedPull()
        compose.onAllNodesWithText("Retry", substring = false).assertCountEquals(1)

        api.on("$base/health-sources", source("Garmin Connect"))
        compose.onNodeWithText("Retry", substring = false).performClick()
        // The file-format choice already says Garmin Connect before this response arrives.
        compose.awaitText("Remove Garmin Connect")
        compose.onAllNodesWithText("Garmin Connect", substring = false).assertCountEquals(2)
        compose.onNodeWithText("Pixel 9 · Health Connect").assertDoesNotExist()
        assertGetCount("$base/health-sources", 3)
        assertGetCount("$base/members", 1)
        compose.onNodeWithText("Showing registered sources from", substring = true).assertDoesNotExist()
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    @Test fun assistantInitialHistoryFailureIsContextualAndRetryable() {
        assistantFixtures(threadBody = "{}", threadCode = 503)
        compose.renderScreen { AssistantScreen(api.repository(), testSession()) }

        compose.awaitText("History")
        compose.onNodeWithText("History", substring = false).performClick()
        compose.awaitText("Conversation history could not be loaded")
        compose.shows("This chat is unchanged. You can retry loading saved conversations.")
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)

        api.on("$base/assistant/threads", "[]")
        compose.onNodeWithText("Try again", substring = false)
            .performScrollTo()
            .assertIsDisplayed()
            .performClick()
        awaitGetCount("$base/assistant/threads", 2)
        compose.awaitText("Summarise my recent lab results")
        assertGetCount("$base/assistant/threads", 2)
        assertGetCount("$base/members", 1)
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    @Test fun assistantPullRefreshesOnlyHistoryAndPreservesSelectedThreadTranscriptAndDraft() {
        assistantFixtures(threadBody = assistantThreads("Baseline history"))
        api.on("$base/assistant/threads/thread-1", assistantThread())
        compose.renderScreen { AssistantScreen(api.repository(), testSession()) }
        compose.awaitText("History")
        compose.onNodeWithText("History", substring = false).performClick()
        compose.awaitText("Baseline history")
        compose.onNodeWithText("Baseline history", substring = false).performClick()
        compose.awaitText("Existing answer from this thread.")
        compose.onNodeWithText("Ask about your records…", substring = false).performTextInput("Unsent draft")
        compose.onNodeWithText("History", substring = false).performClick()

        api.on("$base/assistant/threads", assistantThreads("Updated history"), bodyDelayMs = 300)
        pullDown()
        awaitGetCount("$base/assistant/threads", 2)
        compose.onNodeWithText("Baseline history").assertExists()
        compose.onNodeWithText("Existing answer from this thread.").assertExists()
        compose.onNodeWithText("Unsent draft", substring = false).assertExists()
        compose.awaitText("Updated history")
        assertAllowedPull()
        assertPullState("Pull to refresh")
        compose.onNodeWithText("Existing answer from this thread.").assertExists()
        compose.onNodeWithText("Unsent draft", substring = false).assertExists()

        // Opening the same refreshed summary is a no-op only if selected-thread identity survived.
        compose.onNodeWithText("Updated history", substring = false).performClick()
        assertGetCount("$base/assistant/threads/thread-1", 1)
        assertGetCount("$base/assistant/threads", 2)
        assertGetCount("$base/members", 1)
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    @Test fun measurementsHaveNoPullGestureAndKeepExplicitRefreshAction() {
        api.withAdaptiveMeasurementFixture()
        val day = LocalDate.of(2026, 9, 8)
        val now = Instant.parse("2026-09-08T07:05:00Z").toEpochMilli()
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MeasurementsScreen(
                vm,
                testSession(onboarding = mapOf("measurements" to "done")),
                preselectMemberId = "mem-1",
                preselectMetric = "blood_pressure",
                currentDay = day,
                currentTimeMillis = now,
                onLogReading = { _, _, _ -> },
                readClock = { now },
            )
        }
        compose.awaitText("128/82")
        compose.awaitText("Target 110")
        awaitNetworkQuiet()
        val before = api.requests.toList()

        pullDown()
        awaitNetworkQuiet()

        assertEquals("A pull gesture must not issue any measurements GET", before, api.requests.toList())
        compose.onAllNodesWithTag(PULL_REFRESH_TAG).assertCountEquals(0)
        // The explicit refresh lives in the metric page's "Chart settings" card.
        compose.onNodeWithText("Refresh readings", substring = false).performScrollTo().assertIsDisplayed()
        assertOnlyReads()
    }

    @Test fun immunizationsHaveNoPullGestureAndKeepExplicitActions() {
        api.strict()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","birth_date":"2019-01-01","is_self":true}]""")
            .on("$base/immunizations", """[{"id":"imm-1","member_id":"mem-1","vaccine_code":"hepb","dose_number":1,"given_on":"2026-08-01"}]""")
        val now = Instant.parse("2026-09-08T07:05:00Z").toEpochMilli()
        compose.renderScreen {
            ImmunizationsScreen(api.repository(), testSession(), "mem-1", LocalDate.of(2026, 9, 8), { now })
        }
        compose.awaitText("Schedule details & record a dose")
        awaitNetworkQuiet()
        val before = api.requests.toList()

        pullDown()
        awaitNetworkQuiet()

        assertEquals("A pull gesture must not issue any immunisations GET", before, api.requests.toList())
        compose.onAllNodesWithTag(PULL_REFRESH_TAG).assertCountEquals(0)
        compose.onNodeWithText("Schedule details & record a dose").assertIsDisplayed()
        assertOnlyReads()
        api.assertNoUnmatchedRequests()
    }

    private fun integrationFixtures(
        sourceBody: String = source("Pixel 9 · Health Connect"),
        sourceCode: Int = 200,
        integrationBody: String = integration("oura", "Maya Ellison"),
        integrationCode: Int = 200,
    ) {
        api.strict()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/health-sources", sourceBody, sourceCode)
            .on("$base/integrations", integrationBody, integrationCode)
    }

    private fun renderIntegrations() {
        val disabled = listOf(
            "libreview", "health_connect", "samsung_health", "file_import",
            "withings", "oura", "fitbit", "dexcom", "strava",
        ).associate { "integration_$it" to false }
        val vm = testViewModel(api.repository())
        compose.renderScreen { IntegrationsScreen(vm, testSession().copy(featureFlags = disabled)) }
    }

    private fun importFixtures(sourceBody: String = source("Pixel 9 · Health Connect"), sourceCode: Int = 200) {
        api.strict()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}]""")
            // The import-history card on this page reads its own list.
            .on("$base/import-runs", """{"runs":[],"limits":{"max_import_rows":50000,"max_parse_rows":200000,"max_upload_mb":25}}""")
            .on("$base/health-sources", sourceBody, sourceCode)
    }

    private fun renderImport() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { ImportDataScreen(vm, testSession()) }
    }

    private fun assistantFixtures(threadBody: String = "[]", threadCode: Int = 200) {
        api.strict()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
            .on("$base/assistant/status", EXTRACTIVE_STATUS)
            .on("$base/assistant/threads", threadBody, threadCode)
    }

    private fun source(label: String) =
        """[{"id":"source-1","member_id":"mem-1","kind":"health_connect","label":"$label","reading_count":42,"last_synced_at":"2026-09-08T07:05:00Z"}]"""

    private fun integration(provider: String, memberName: String) =
        """[{"id":"wear-1","member_id":"mem-1","member_name":"$memberName","provider":"$provider","status":"active","reading_count":120,"last_synced_at":"2026-09-08T07:05:00Z"}]"""

    private fun sharesOverview(title: String) =
        """{"items":[{"kind":"document_link","id":"link-1","title":"$title","subtitle":"One document","status":"active","created_at":"2026-09-08","expires_at":"2026-09-15","access_count":2,"password_protected":true}]}"""

    private fun sharingPolicy(enabled: Boolean) =
        """{"id":"policy-1","family_id":"$FAMILY_ID","enabled":$enabled,"max_degree":1,"only_hereditary":true,"receive_history_alerts":true}"""

    private fun assistantThreads(title: String) =
        """[{"id":"thread-1","title":"$title","member_id":"mem-1","member_name":"Maya Ellison","message_count":2,"updated_at":"2026-09-08T07:05:00Z"}]"""

    private fun assistantThread() =
        """{"id":"thread-1","title":"Baseline history","member_id":"mem-1","member_name":"Maya Ellison","messages":[{"id":"message-1","role":"user","content":"Existing question.","citations":[],"sent_at":"2026-09-08T07:04:00Z"},{"id":"message-2","role":"assistant","content":"Existing answer from this thread.","citations":[],"sent_at":"2026-09-08T07:05:00Z"}]}"""

    private fun pullDown() {
        val tagged = compose.onAllNodesWithTag(PULL_REFRESH_TAG).fetchSemanticsNodes().isNotEmpty()
        val target = if (tagged) compose.onNodeWithTag(PULL_REFRESH_TAG) else compose.onRoot()
        target.performTouchInput {
            swipe(
                start = percentOffset(0.5f, 0.28f),
                end = percentOffset(0.5f, 0.86f),
                durationMillis = 700,
            )
        }
        compose.waitForIdle()
    }

    private fun assertPullState(state: String) {
        compose.onNodeWithTag(PULL_REFRESH_TAG).assert(hasStateDescription(state))
    }

    private fun assertAllowedPull() {
        compose.onAllNodesWithTag(PULL_REFRESH_TAG).assertCountEquals(1)
    }

    private fun awaitGetCount(path: String, count: Int) {
        compose.waitUntil(5_000) { api.requests.count { it == "GET $path" } == count }
    }

    private fun assertGetCount(path: String, count: Int) {
        assertEquals("GET $path requests: ${api.requests}", count, api.requests.count { it == "GET $path" })
    }

    private fun assertOnlyReads() {
        assertTrue("Unexpected write request: ${api.requests}", api.requests.all { it.startsWith("GET ") })
    }

    private fun awaitNetworkQuiet(quietMillis: Long = 250) {
        var lastCount = api.requests.size
        var unchangedSince = System.nanoTime()
        compose.waitUntil(5_000) {
            val count = api.requests.size
            if (count != lastCount) {
                lastCount = count
                unchangedSince = System.nanoTime()
            }
            (System.nanoTime() - unchangedSince) / 1_000_000 >= quietMillis
        }
        compose.waitForIdle()
    }

    private companion object {
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
    }
}
