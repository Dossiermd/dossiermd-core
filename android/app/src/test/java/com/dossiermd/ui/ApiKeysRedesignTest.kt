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
class ApiKeysRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        api = FakeApi().strict().on("me/api-tokens", """[
          {"id":"key1","name":"Home dashboard","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"1234","created_at":"2026-03-03","last_used_at":"2026-08-24"},
          {"id":"key2","name":"Old laptop","family_id":"fam-1","scopes":[],"read_only":true,"last_four":"5678","created_at":"2025-09-08"}]
        """).on("me/api-tokens/key1/usage", """{"key_id":"key1","points":[{"day":"2026-08-24","requests":42,"errors":2}]}""")
    }
    @After fun teardown() {
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
        }
    }
    private fun open(theme: ThemeMode = ThemeMode.LIGHT, font: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = font) {
            StandaloneApiKeysScreen(repo, testSession())
        }
        compose.awaitText("Home dashboard")
    }
    @Test fun realListShowsLastUseAndOpensUsage() {
        open()
        compose.onNodeWithText("Unused").assertExists()
        compose.capture("api-keys")
        compose.onNodeWithText("Home dashboard").performClick()
        compose.onAllNodesWithText("Home dashboard").onLast().performClick()
        compose.awaitText("42 requests in the last 30 days · 2 errors")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Old laptop").assertExists()
    }
    @Test fun darkList() { open(ThemeMode.DARK); compose.capture("api-keys-dark") }
    @Test fun enlargedList() { open(font = 2f); compose.capture("api-keys-large") }
    @Test fun failedRevokeKeepsConfirmationAndAllowsRetry() {
        open()
        compose.onNodeWithText("Home dashboard").performClick()
        compose.onNodeWithText("Revoke").performClick()
        api.on("me/api-tokens/key1", "{}", statusCode = 503)
        compose.onNodeWithText("Revoke key").performClick()
        compose.awaitText("Could not revoke the key. Try again.")
        compose.onNodeWithText("Revoke key").assertIsEnabled()
        api.on("me/api-tokens/key1", "", statusCode = 204)
        api.on("me/api-tokens", "[]")
        compose.onNodeWithText("Revoke key").performClick()
        compose.awaitText("You have no API keys.")
        Assert.assertEquals(2, api.requests.count { it == "DELETE me/api-tokens/key1" })
    }
}
