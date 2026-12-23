package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Drive the actual create form and assert the retry's key on the HTTP requests. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HubCreateRetryTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("families/$FAMILY_ID/hub-templates", "[]")
            .on("families/$FAMILY_ID/records", "[]")
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline() }

    // TWIN: Swift testClinicalHiddenHubDoesNotReadOptionsUntilOpened / web NewHubDialog tests.
    @Test fun hiddenCreateDoesNotReadOptionsUntilOpened() {
        val visible = androidx.compose.runtime.mutableStateOf(false)
        val repo = api.repository()
        compose.renderScreen { NewHubDialog(repo, FAMILY_ID, "mem-1", visible = visible.value, onDismiss = {}, onCreated = {}, session = testSession(featureFlags = TEST_FEATURE_FLAGS + ("hub_builder" to true))) }
        compose.waitForIdle()
        Assert.assertFalse(api.requests.any { it.contains("hub-templates") || it.contains("/records") })
        compose.runOnIdle { visible.value = true }
        compose.awaitText("Name")
        compose.waitUntilShowing(5_000) { api.requests.any { it.contains("hub-templates") } && api.requests.any { it.contains("/records") } }
    }

    @Test fun retryResendsTheOpenFormsKey() {
        val path = "families/$FAMILY_ID/members/mem-1/hubs"
        api.onMethod(path, "POST", "{}", statusCode = 503)
        var created = 0
        val session = androidx.compose.runtime.mutableStateOf(testSession(featureFlags = TEST_FEATURE_FLAGS + ("hub_builder" to true)))
        val repo = api.repository()
        compose.renderScreen {
            NewHubDialog(repo, FAMILY_ID, "mem-1", onDismiss = {}, onCreated = { created++ },
                session = session.value,
            )
        }
        compose.awaitText("Name")
        compose.onNodeWithText("Name").performTextInput("Energy")
        compose.onNodeWithText("Create").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Energy").assertExists()
        compose.runOnIdle { session.value = session.value.copy(featureFlagsError = true) }
        compose.onNodeWithText("Energy").assertExists()
        compose.onNodeWithText("Create").assertIsNotEnabled()
        api.onMethod(path, "POST", """{"id":"h1","member_id":"mem-1","title":"Energy","default_window":{"preset":"90d"},"tiles":[]}""", statusCode = 201)
        compose.onNodeWithText("Retry").performClick()
        compose.waitUntilShowing(5_000) { created == 1 }
        api.assertOneCreateKey(path)
    }
}
