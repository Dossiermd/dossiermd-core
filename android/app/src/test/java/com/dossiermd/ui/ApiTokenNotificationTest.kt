package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ApiTokenNotificationTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val path = "families/$FAMILY_ID/notifications"

    @Before fun setup() {
        api = FakeApi().strict().on(path,
            """[{"id":"token-added","kind":"security_api_token","read":false}]""")
            .onMethod("$path/token-added/read", "POST", "{}")
    }
    @After fun teardown() { api.stop() }

    @Test fun tokenAddedNoticeNamesSecurityActionAndOpensExistingApiKeysScreen() {
        val repo = api.repository()
        var route = ""
        compose.renderScreen { NotificationsScreen(repo, testSession(), {}, { route = it }) }
        compose.awaitText("1 unread")
        compose.onNodeWithText("Security").assertIsDisplayed()
        compose.onNodeWithText("Review your API tokens in Settings → Advanced → API keys.").assertIsDisplayed()
        compose.onNodeWithText("API token added").assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals("api-keys", route) }
        compose.waitUntil(5_000) { api.requests.contains("POST $path/token-added/read") }
        api.assertNoUnmatchedRequests()
    }
}
