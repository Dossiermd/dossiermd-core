package com.dossiermd.ui

import com.dossiermd.data.prepareChanges
import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import okhttp3.mockwebserver.MockResponse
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
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AuthRetryFormsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi() }
    @After fun cleanup() { api.stop() }

    private fun waits(path: String) {
        api.onMethodResponse(path, "POST") {
            MockResponse().setResponseCode(429).setHeader("Content-Type", "application/json")
                .setHeader("Retry-After", "120").setBody("{}")
        }
    }

    @Test fun revoke429WaitExpiresWithoutReplayingAndSurvivesClosingTheDialog() = revokeWait(deferred = false)
    @Test fun deferredRefreshRevokeWaitExpiresWithoutReplayingAndSurvivesClosingTheDialog() = revokeWait(deferred = true)

    private fun revokeWait(deferred: Boolean) {
        val path = "me/api-tokens/key-1"
        val now = mutableStateOf(1_000.0)
        val attempts = java.util.concurrent.atomic.AtomicInteger()
        api.onMethodResponse(path, "DELETE") {
            attempts.incrementAndGet()
            MockResponse().setResponseCode(429).setHeader("Content-Type", "application/json")
                .setHeader("Retry-After", "120").setBody("{}")
        }
        val client = if (deferred) okhttp3.OkHttpClient.Builder().addInterceptor {
            attempts.incrementAndGet()
            throw com.dossiermd.data.RefreshDeferredIOException(parseAuthRetry("120", null, now.value))
        }.build() else null
        val repo = api.repository(client = client)
        val token = com.dossiermd.data.ApiTokenOut(id = "key-1", name = "Dashboard", family_id = FAMILY_ID,
            last_four = "1234", created_at = "2026-10-12T09:00:00Z")
        compose.renderScreen {
            ApiKeyRow(
                repo, token, refreshVersion = 0,
                onUsageOpenChange = { _, _ -> }, onReadingChange = {}, onRefresh = {},
                onAuthorizationError = { false }, onChanged = {}, retryClock = { now.value },
            )
        }
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke key", substring = false).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Too many attempts. Try again in 2 minutes.")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
        compose.onNodeWithText("Revoke key", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled().performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Too many attempts. Try again in 2 minutes.").assertExists()
        compose.onNodeWithText("Revoke key", substring = false).assertIsNotEnabled()
        compose.runOnIdle { now.value = 1_119.99 }
        compose.onNodeWithText("Revoke key", substring = false).assertIsNotEnabled()
        compose.runOnIdle { now.value = 1_120.0 }
        compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
        assertEquals(1, attempts.get())
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        assertEquals(2, attempts.get())
    }

    @Test fun passwordChangeWaitRetainsBothFieldsAndAllowsCancel() {
        waits(com.dossiermd.data.CHANGE_PASSWORD_PATH)
        val repo = api.repository().prepareChanges()
        kotlinx.coroutines.runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        compose.renderScreen { ChangePasswordDialog(repo, me = testSession().me) {} }
        compose.onNodeWithText("Current password").performTextInput("current-password")
        compose.onNodeWithText("New password").performTextInput("replacement-password")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled()
        compose.onNodeWithText("Current password").assertTextContains("current-password")
    }

    @Test fun emailChangeWaitRetainsTheAddressAndPassword() {
        waits("auth/change-email")
        val repo = api.repository().prepareChanges()
        compose.renderScreen { ChangeEmailDialog(repo, onChanged = {}, onDismiss = {}, me = testSession().me) }
        compose.onNodeWithText("New email address").performTextInput("new@example.test")
        compose.onNodeWithText("Current password").performTextInput("current-password")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("new@example.test").assertExists()
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled()
    }

    @Test fun confirmWaitDoesNotDisableResendingTheEmailCode() {
        waits("auth/email/confirm")
        val repo = api.repository()
        compose.renderScreen { EmailCodeField(repo, "test@example.test", true, false, onConfirmed = {}) }
        compose.onNodeWithContentDescription("6-digit code").performTextInput("123456")
        compose.onNodeWithText("Confirm", substring = false).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Confirm", substring = false).assertIsNotEnabled()
        compose.onNodeWithText(RESEND_COPY).assertIsEnabled()
    }

    @Test fun resendWaitDoesNotDisableConfirmingAnAlreadyDeliveredCode() {
        waits("auth/email/resend")
        val repo = api.repository()
        compose.renderScreen { EmailCodeField(repo, "test@example.test", true, false, onConfirmed = {}) }
        compose.onNodeWithContentDescription("6-digit code").performTextInput("123456")
        compose.onNodeWithText(RESEND_COPY).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText(RESEND_COPY).assertIsNotEnabled()
        compose.onNodeWithText("Confirm", substring = false).assertIsEnabled()
    }

    @Test fun factorSetupWaitDisablesOnlyItsAction() {
        api.on("auth/2fa/status", """{"enabled":false}""")
        waits("auth/2fa/setup")
        val repo = api.repository()
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText(TOTP_SETUP)
        compose.onNodeWithText(TOTP_SETUP).performClick()
        // Setup needs the current password; the button stays disabled without it.
        compose.onNodeWithText("Current password").performTextInput("current-password")
        compose.onNodeWithText("Continue").performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Continue").assertIsNotEnabled()
    }

    @Test fun factorEnableWaitKeepsTheCodePasswordAndCancel() {
        api.on("auth/2fa/status", """{"enabled":false}""")
        api.on("auth/2fa/setup", """{"secret":"secret","uri":"otpauth://totp/test"}""")
        waits("auth/2fa/enable")
        val repo = api.repository()
        kotlinx.coroutines.runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText(TOTP_SETUP)
        compose.onNodeWithText(TOTP_SETUP).performClick()
        // The password typed to start setup is the one the enable step keeps.
        compose.onNodeWithText("Current password").performTextInput("current-password")
        compose.onNodeWithText("Continue").performClick()
        compose.awaitText(TOTP_ADDED)
        compose.onNodeWithText(TOTP_ADDED).performClick()
        compose.onNodeWithText("6-digit code").performTextInput("123456")
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Confirm & enable").assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsEnabled()
        compose.onNodeWithText("6-digit code").assertTextContains("123456")
        // The emailed code lifts this wait, so it is offered now and not before.
        compose.onNodeWithText("Email me a sign-in link").assertExists()
    }

    @Test fun recoveryReissueWaitKeepsThePasswordAndAllowsCancel() {
        waits("units/$FAMILY_ID/recovery-phrase")
        val repo = api.repository()
        compose.renderScreen { ReissueRecoveryDialog(repo, FAMILY_ID) {} }
        compose.onNodeWithText("Current password").performTextInput("current-password")
        compose.onNodeWithText("Reissue", substring = false).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Reissue", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsEnabled()
        compose.onNodeWithText("Current password").assertTextContains("current-password")
    }
}
