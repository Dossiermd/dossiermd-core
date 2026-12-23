package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.*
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
class TwoFactorSettingsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        api = FakeApi().strict().on("auth/2fa/status", """{"enabled":false}""")
            .onMethod("auth/2fa/setup", "POST", """{"secret":"secret","uri":"otpauth://test"}""")
        signedInWith(com.dossiermd.data.NativeRefreshFixtures.pair())
    }
    /** The session that replaces this one, as every two-factor change answers. */
    private val replacement = com.google.gson.Gson().toJson(
        com.dossiermd.data.NativeRefreshFixtures.pair(0, com.dossiermd.data.NativeRefreshFixtures.OTHER_SID))
    private fun signedInWith(pair: com.dossiermd.data.TokenPair) = kotlinx.coroutines.runBlocking { api.repository().tokens.save(pair) }
    @After fun cleanup() {
        kotlinx.coroutines.runBlocking { api.repository().tokens.clear() }
        api.stop()
    }

    /** A change's own deadline runs on the real clock: once sent, the screen can't cut it short. */
    private fun awaitChangeDeadline() = compose.waitUntil(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS + 10_000) {
        compose.onAllNodesWithText(UNCONFIRMED_WRITE_MESSAGE).fetchSemanticsNodes().isNotEmpty()
    }

    private fun prepareEnable(repo: com.dossiermd.data.DossierMDRepository = api.repository()) {
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText("Set up two-factor authentication")
        // Setup needs the current password; the same field carries into enable.
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("current password")
        compose.onNodeWithText("Set up two-factor authentication").performClick()
        compose.awaitText("Confirm & enable")
        compose.onNodeWithText("Code from app").performTextInput("123456")
    }

    @Test fun setupSecretCopyIsSensitiveAndConfirmsWithoutEnablingTwoFactor() {
        prepareEnable()
        compose.onNodeWithContentDescription("Copy setup secret").performClick()
        compose.onNodeWithText("Secret copied").assertExists()
        val context = org.robolectric.RuntimeEnvironment.getApplication()
        val clipboard = context.getSystemService(android.content.Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
        assertEquals("secret", clipboard.primaryClip!!.getItemAt(0).text.toString())
        assertTrue(clipboard.primaryClipDescription!!.extras!!.getBoolean(android.content.ClipDescription.EXTRA_IS_SENSITIVE))
        assertFalse(api.requests.contains("POST auth/2fa/enable"))
        api.assertNoUnmatchedRequests()
    }

    @Test fun enableBlocksDuplicateTapsAndCancelWhilePending() {
        api.onMethod("auth/2fa/enable", "POST", """{"recovery_codes":["saved-code"],"session":$replacement}""", bodyDelayMs = 1500)
        prepareEnable()
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.onNodeWithText("Confirm & enable").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        compose.awaitText("Save your recovery codes")
        assertEquals(1, api.requests.count { it == "POST auth/2fa/enable" })
        // An old server sent no generation: Finish can never be enabled (no invented UUID).
        compose.onNodeWithText(RECOVERY_FINISH).assertIsNotEnabled()
        api.assertNoUnmatchedRequests()
    }

    @Test fun finishAcknowledgesTheShownGenerationOnceAndNeverReEnables() {
        api.onMethod("auth/2fa/enable", "POST", """{"recovery_codes":["rc-one"],"recovery_generation":"00000000-0000-4000-8000-000000000002","session":$replacement}""")
        api.onMethod("auth/2fa/recovery/acknowledge", "POST", "", statusCode = 204)
        prepareEnable()
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.awaitText("rc-one")
        compose.onNodeWithText(RECOVERY_FINISH).assertIsNotEnabled()
        compose.onNodeWithText(RECOVERY_SAVED_LABEL).performClick()
        compose.onNodeWithText(RECOVERY_FINISH).assertIsEnabled().performClick()
        compose.waitUntil(5000) { api.requests.contains("POST auth/2fa/recovery/acknowledge") }
        compose.waitUntil(5000) { compose.onAllNodesWithText("rc-one").fetchSemanticsNodes().isEmpty() }
        assertEquals(1, api.requests.count { it == "POST auth/2fa/enable" })
        assertEquals(1, api.requests.count { it == "POST auth/2fa/recovery/acknowledge" })
    }

    @Test fun anEnabledAccountOffersAnExplicitReissueWithFreshProof() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        api.onMethod("auth/2fa/enable", "POST", """{"recovery_codes":["rc-new"],"recovery_generation":"00000000-0000-4000-8000-000000000003","session":$replacement}""")
        val repo = api.repository()
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText(RECOVERY_REISSUE_WARNING)
        compose.onNodeWithText(RECOVERY_GET_NEW).assertIsNotEnabled()
        compose.onNodeWithText("Code for new recovery codes").performTextInput("654321")
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText(RECOVERY_GET_NEW).performClick()
        compose.awaitText("rc-new")
        assertEquals(1, api.requests.count { it == "POST auth/2fa/enable" })
    }

    @Test fun disableBlocksDuplicateTapsAndShowsTheRateLimitDetail() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        api.onMethod("auth/2fa/disable", "POST", """{"detail":"Too many attempts. Please wait a moment and try again."}""", statusCode = 429, bodyDelayMs = 1500)
        val repo = api.repository()
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText("Disable")
        compose.onNodeWithText("Enter a current code to disable").performTextInput("123456")
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText("Disable").performClick()
        compose.onNodeWithText("Disable").assertIsNotEnabled().tapEvenIfDisabled()
        compose.awaitText("Too many attempts. Try again in 1 minute.")
        compose.onNodeWithText("Disable").assertIsNotEnabled()
        assertEquals(1, api.requests.count { it == "POST auth/2fa/disable" })
        api.assertNoUnmatchedRequests()
    }

    @Test fun enableValidationUsesPlainCopyAndCanBeRetried() {
        api.onMethod("auth/2fa/enable", "POST", """{"detail":[{"loc":["body","current_password"],"msg":"Field required"}]}""", statusCode = 422)
        prepareEnable()
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.awaitText("Enter your current password and the 6-digit code from your app.")
        compose.onNodeWithText("Confirm & enable").assertIsEnabled()
        api.assertNoUnmatchedRequests()
    }

    @Test fun disableValidationUsesPlainCopyAndCanBeRetried() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        api.onMethod("auth/2fa/disable", "POST", """{"detail":[{"msg":"String should have at least 4 characters"}]}""", statusCode = 422)
        val repo = api.repository()
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText("Disable")
        compose.onNodeWithText("Enter a current code to disable").performTextInput("123")
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText("Disable").performClick()
        compose.awaitText("Enter the 6-digit code from your app or a recovery code.")
        compose.onNodeWithText("Disable").assertIsEnabled()
        api.assertNoUnmatchedRequests()
    }
    @Test fun unknownEnableChecksStatusAndRetainsAWorkingRecoveryCodesRetry() {
        api.onMethod("auth/2fa/enable", "POST", "{}", statusCode = 503)
        api.onMethod("auth/refresh", "POST", "{}", statusCode = 503)
        prepareEnable()
        api.on("auth/2fa/status", """{"enabled":true}""")
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.awaitText("Two-factor authentication is on, but the recovery codes weren't received. Press Get recovery codes to replace them and see the codes that work.")
        compose.onNodeWithText("Get recovery codes").assertIsEnabled()
        compose.onNode(hasText("Current password") and hasSetTextAction()).assertTextContains("current password")
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        assertEquals(2, api.requests.count { it == "GET auth/2fa/status" })
        // The refresh that asks about the change now answers, so the retry may send another one.
        api.onMethod("auth/refresh", "POST", com.google.gson.Gson().toJson(com.dossiermd.data.NativeRefreshFixtures.pair(8)), statusCode = 200)
        api.onMethod("auth/2fa/enable", "POST", """{"recovery_codes":["working-code"],"session":$replacement}""", statusCode = 200)
        compose.onNodeWithText("Get recovery codes").performClick()
        compose.awaitText("working-code")
        assertEquals(2, api.requests.count { it == "POST auth/2fa/enable" })
        api.assertNoUnmatchedRequests()
    }

    @Test fun aLostEnableAnswerSaysTheCodesNeverArrived() {
        api.onMethod("auth/2fa/enable", "POST", "{}", statusCode = 500)
        api.onMethod("auth/refresh", "POST", replacement)
        prepareEnable()
        api.on("auth/2fa/status", """{"enabled":true}""")
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.awaitText(RECOVERY_NOT_SHOWN)
        compose.awaitText(RECOVERY_GET_NEW)
        assertEquals(1, api.requests.count { it == "POST auth/2fa/enable" })
    }

    @Test fun neverAnsweringEnableReleasesAtCanonicalDeadlineAndStatusCheckIsBounded() {
        val base = api.repository()
        val started = kotlinx.coroutines.CompletableDeferred<Unit>()
        var reads = 0
        val service = object : com.dossiermd.data.ApiService by base.rawApi {
            override suspend fun twofaEnable(body: com.dossiermd.data.TwoFAEnableRequest): com.dossiermd.data.TwoFAEnableResponse {
                started.complete(Unit)
                kotlinx.coroutines.awaitCancellation()
            }
            override suspend fun twofaStatus(): com.dossiermd.data.TwoFAStatus {
                if (++reads == 1) return com.dossiermd.data.TwoFAStatus(false)
                kotlinx.coroutines.awaitCancellation()
            }
        }
        prepareEnable(com.dossiermd.data.DossierMDRepository(service, base.tokens, base.health))
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.waitUntil(5000) { started.isCompleted }
        awaitChangeDeadline()
        compose.onNodeWithText("Confirm & enable").assertIsEnabled()
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.SESSION_DEADLINE_MS + 1000)
        compose.awaitText("Two-factor status couldn't be checked. Connect to the internet and try again.")
        compose.onNodeWithText("Retry").assertIsEnabled()
    }

    @Test fun ordinaryStatusReadKeepsItsTwentySecondDeadline() {
        val base = api.repository()
        val started = kotlinx.coroutines.CompletableDeferred<Unit>()
        val service = object : com.dossiermd.data.ApiService by base.rawApi {
            override suspend fun twofaStatus(): com.dossiermd.data.TwoFAStatus {
                started.complete(Unit)
                kotlinx.coroutines.awaitCancellation()
            }
        }
        val repo = com.dossiermd.data.DossierMDRepository(service, base.tokens, base.health)
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.waitUntil(5000) { started.isCompleted }
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.SESSION_DEADLINE_MS + 1000)
        compose.onNodeWithText("Two-factor status couldn't be checked. Connect to the internet and try again.").assertDoesNotExist()
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS)
        compose.awaitText("Two-factor status couldn't be checked. Connect to the internet and try again.")
        compose.onNodeWithText("Retry").assertIsEnabled()
    }

    @Test fun neverAnsweringSetupReleasesAtCanonicalDeadline() {
        val base = api.repository()
        val started = kotlinx.coroutines.CompletableDeferred<Unit>()
        val service = object : com.dossiermd.data.ApiService by base.rawApi {
            override suspend fun twofaSetup(body: com.dossiermd.data.TwoFASetupRequest): com.dossiermd.data.TwoFASetupResponse {
                started.complete(Unit)
                kotlinx.coroutines.awaitCancellation()
            }
        }
        val repo = com.dossiermd.data.DossierMDRepository(service, base.tokens, base.health)
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText("Set up two-factor authentication")
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText("Set up two-factor authentication").performClick()
        compose.waitUntil(5000) { started.isCompleted }
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1000)
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("Set up two-factor authentication").assertIsEnabled()
    }

    @Test fun neverAnsweringDisableReleasesAtCanonicalDeadline() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        val base = api.repository()
        val started = kotlinx.coroutines.CompletableDeferred<Unit>()
        val service = object : com.dossiermd.data.ApiService by base.rawApi {
            override suspend fun twofaDisable(body: com.dossiermd.data.TwoFACodeRequest): retrofit2.Response<com.dossiermd.data.TwoFADisableResponse> {
                started.complete(Unit)
                kotlinx.coroutines.awaitCancellation()
            }
        }
        val repo = com.dossiermd.data.DossierMDRepository(service, base.tokens, base.health)
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText("Disable")
        compose.onNodeWithText("Enter a current code to disable").performTextInput("123456")
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText("Disable").performClick()
        compose.waitUntil(5000) { started.isCompleted }
        awaitChangeDeadline()
        compose.awaitText("Disable")
        compose.onNodeWithText("Disable").assertIsEnabled()
    }

}
