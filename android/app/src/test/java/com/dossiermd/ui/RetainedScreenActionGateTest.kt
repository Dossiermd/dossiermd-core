package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RetainedScreenActionGateTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() { OfflineState.markOnline(); ActivePerson.memberId = null; api = FakeApi() }
    @After fun close() { api.stop(); OfflineState.markOnline(); ActivePerson.memberId = null }

    @Test fun sharingRemainsReadableButRevocationNeedsAConnection() {
        api.on("$base/shares/overview", """{"items":[{"id":"l","kind":"report_link","title":"Health report","subtitle":"profile","status":"active","created_at":"2026-10-08"}]}""")
            .on("$base/sharing-policy", """{"enabled":false,"max_degree":1,"only_hereditary":true,"receive_history_alerts":true}""")
        val repo = api.repository()
        compose.renderScreen { SharingScreen(repo, testSession()) }
        compose.awaitText("Health report")
        compose.runOnIdle { OfflineState.markOffline(1_000) }
        compose.onNodeWithText("Health report").assertExists()
        compose.onNodeWithText("Revoke all").assertIsNotEnabled()
        compose.onNodeWithText("Connect to revoke access or change sharing settings.").assertExists()
    }

    @Test fun existingCycleDayKeepsItsFormButRequiresConnectionToUpdate() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/cycle-logs", """[{"id":"c","member_id":"mem-1","logged_on":"2026-10-08","flow":"light","symptoms":[]}]""")
            .on("$base/pregnancies", "[]").on("$base/events", "[]")
            .on("$base/cycle-preference", """{"member_id":"mem-1"}""").on("$base/usage", """{"default_private":false}""")
        val repo = api.repository()
        val vm = testViewModel(repo)
        compose.renderScreen { CycleScreen(vm, testSession(), currentDay = "2026-10-08") }
        compose.awaitText("Cycle tools")
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Update day").performScrollTo().assertIsEnabled()
        compose.runOnIdle { OfflineState.markOffline(1_000) }
        compose.onNodeWithText("Update day").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Clear this day").assertIsNotEnabled()
        compose.onNodeWithText("Connect to update or delete an existing cycle day.").assertExists()
        compose.onNodeWithText("Notes").assertIsEnabled()
    }
}
