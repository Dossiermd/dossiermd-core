package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ApiKeySuccessParityTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val identity = mutableStateOf(testSession())
    private val capturedAt = Instant.parse("2026-09-12T13:26:00Z").toEpochMilli()
    private var previousTimeStyle = "auto"
    private var previousTimeZone: String? = null
    private val list = """[{"id":"key1","name":"Home dashboard","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"1234","created_at":"2026-03-03","last_used_at":"2026-08-24"}]"""
    @Before fun setup() {
        previousTimeStyle = DateFormatPrefs.timeStyle
        previousTimeZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeStyle = "h24"
        DateFormatPrefs.timeZone = "UTC"
        api = FakeApi().on("me/api-tokens", list)
    }
    @After fun close() {
        DateFormatPrefs.timeStyle = previousTimeStyle
        DateFormatPrefs.timeZone = previousTimeZone
        api.stop()
    }
    private fun open(large: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            StandaloneApiKeysScreen(repo, identity.value, now = { capturedAt })
        }
        compose.awaitText("Home dashboard")
        compose.onNodeWithText("Home dashboard").performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
    }
    private fun revoke() {
        api.onMethod("me/api-tokens/key1", "DELETE", "", statusCode = 204)
        compose.onNodeWithText("Revoke key", substring = false).performClick()
        compose.awaitText("Its access has ended.")
    }
    @Test fun receiptKeepsKeyRevokedEvenWhenListRefreshReturnsOlderData() = success(false)
    @Test fun enlargedReceiptIsReadableAndRevokedDetailsCannotWriteAgain() = success(true)
    private fun success(large: Boolean) {
        open(large); revoke()
        compose.awaitText("No active keys")
        compose.onNodeWithText("Key revoked", ignoreCase = true).assertIsDisplayed()
        compose.onNodeWithText("Its access has ended.", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Home dashboard", substring = false).assertDoesNotExist()
        compose.capture(if (large) "api-key-revoked-success-dark-large" else "api-key-revoked-success-light")
        compose.onNodeWithText("Revoked keys (1)").performScrollTo().performClick()
        compose.onNodeWithText("Home dashboard", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Revoke", substring = false).assertDoesNotExist()
        Assert.assertEquals(1, api.requests.count { it == "DELETE me/api-tokens/key1" })
    }
    @Test fun refreshFailureDoesNotTurnSuccessfulRevokeIntoFailure() {
        open()
        api.on("me/api-tokens", "{}", statusCode = 503)
        revoke()
        compose.awaitText("API keys last updated")
        compose.onNodeWithText("API keys last updated 13:26", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Its access has ended.", substring = true).assertIsDisplayed()
        compose.capture("api-key-revoked-refresh-failed")
        api.on("me/api-tokens", list)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("No active keys")
        Assert.assertEquals(1, api.requests.count { it == "DELETE me/api-tokens/key1" })
    }
    @Test fun failedDeleteNeverShowsSuccessAndRetryUsesTheSameKey() {
        open()
        api.onMethod("me/api-tokens/key1", "DELETE", "{}", statusCode = 503)
        compose.onNodeWithText("Revoke key", substring = false).performClick()
        compose.awaitText("Could not revoke the key. Try again.")
        compose.onNodeWithText("Its access has ended.", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Revoke key", substring = false).assertIsEnabled()
        revoke()
        Assert.assertEquals(2, api.requests.count { it == "DELETE me/api-tokens/key1" })
    }
    @Test fun changedAccountClearsReceiptAndSelectedKeyOnTheSameRepository() {
        open(); revoke(); compose.awaitText("No active keys")
        compose.runOnIdle { identity.value = identity.value.copy(me = identity.value.me.copy(id = "other-account")) }
        compose.awaitText("Home dashboard")
        compose.onNodeWithText("Its access has ended.", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Revoked keys (1)").assertDoesNotExist()
        compose.onNodeWithText("Home dashboard").performClick()
        compose.onNodeWithText("Revoke", substring = false).assertIsEnabled()
        Assert.assertEquals(1, api.requests.count { it == "DELETE me/api-tokens/key1" })
    }
}
