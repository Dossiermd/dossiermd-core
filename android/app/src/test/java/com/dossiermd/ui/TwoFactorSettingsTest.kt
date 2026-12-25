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
            .onMethod("auth/2fa/setup", "POST", """{"secret":"secret","uri":"otpauth://totp/test"}""")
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
        openAppStep()
        compose.onNodeWithText(TOTP_ADDED).performClick()
        compose.awaitText("Confirm & enable")
        compose.onNodeWithText("6-digit code").performTextInput("123456")
    }

    /** Setup needs the current password; the same entry carries into enable. */
    private fun openAppStep() {
        compose.awaitText(TOTP_SETUP)
        compose.onNodeWithText(TOTP_SETUP).performClick()
        compose.awaitText(TOTP_STEP_PASSWORD)
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("current password")
        compose.onNodeWithText("Continue").performClick()
        compose.awaitText(TOTP_STEP_APP)
    }

    /** An enabled account's two forms open from their own buttons. */
    private fun openForm(repo: com.dossiermd.data.DossierMDRepository, button: String, codeLabel: String, code: String) {
        compose.renderScreen { Column { TwoFactorSettings(repo) } }
        compose.awaitText(button)
        compose.onNodeWithText(button).performClick()
        compose.awaitText(codeLabel)
        compose.onNodeWithText(codeLabel).performTextInput(code)
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
    }
    /** The form's confirm; its heading carries the same words. */
    private fun confirm(label: String) = compose.onNode(hasText(label) and hasClickAction())

    @Test fun theSetupLinkOpensAnAuthenticatorAppAndTheCodeStepWaits() {
        compose.renderScreen { Column { TwoFactorSettings(api.repository()) } }
        openAppStep()
        compose.onNodeWithText(TOTP_OPEN_APP).performClick()
        compose.awaitText(TOTP_STEP_CODE)
        val sent = org.robolectric.Shadows.shadowOf(org.robolectric.RuntimeEnvironment.getApplication()).nextStartedActivity
        assertEquals("otpauth://totp/test", sent.dataString)
        // The password was typed once; this step asks only for the code.
        compose.onNodeWithText("Current password").assertDoesNotExist()
    }

    @Test fun aPhoneWithoutAnAuthenticatorAppSaysSoAndKeepsTheKey() {
        org.robolectric.Shadows.shadowOf(org.robolectric.RuntimeEnvironment.getApplication()).checkActivities(true)
        compose.renderScreen { Column { TwoFactorSettings(api.repository()) } }
        openAppStep()
        compose.onNodeWithText(TOTP_OPEN_APP).performClick()
        compose.awaitText(TOTP_NO_APP)
        compose.onNodeWithText(TOTP_COPY_KEY).assertExists()
    }

    @Test fun onlyAnAuthenticatorLinkIsOpened() {
        val context = org.robolectric.RuntimeEnvironment.getApplication()
        for (uri in listOf("https://example.com", "intent://x", "otpauth://hotp/test", "tel:1")) assertFalse(openAuthenticatorApp(context, uri))
        assertNull(org.robolectric.Shadows.shadowOf(context).nextStartedActivity)
    }

    @Test fun aRefusedPasswordIsAskedForAgainAndARefusedCodeIsNot() {
        api.onMethod("auth/2fa/enable", "POST", """{"detail":"Invalid code."}""", statusCode = 400)
        prepareEnable()
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.awaitText("Invalid code.")
        compose.onNodeWithText("Current password").assertDoesNotExist()
        api.onMethod("auth/2fa/enable", "POST", """{"detail":"Current password is incorrect."}""", statusCode = 400)
        compose.onNodeWithText("Confirm & enable").performClick()
        compose.awaitText("Current password")
    }

    @Test fun setupSecretCopyIsSensitiveAndConfirmsWithoutEnablingTwoFactor() {
        compose.renderScreen { Column { TwoFactorSettings(api.repository()) } }
        openAppStep()
        compose.onNodeWithText(TOTP_COPY_KEY).performClick()
        compose.onNodeWithText(TOTP_KEY_COPIED).assertExists()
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
        openForm(repo, RECOVERY_GET_NEW, "Code from your authenticator app", "654321")
        compose.onNodeWithText(RECOVERY_REISSUE_WARNING).assertExists()
        confirm(RECOVERY_GET_NEW).performClick()
        compose.awaitText("rc-new")
        assertEquals(1, api.requests.count { it == "POST auth/2fa/enable" })
    }

    @Test fun disableBlocksDuplicateTapsAndShowsTheRateLimitDetail() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        api.onMethod("auth/2fa/disable", "POST", """{"detail":"Too many attempts. Please wait a moment and try again."}""", statusCode = 429, bodyDelayMs = 1500)
        val repo = api.repository()
        openForm(repo, TOTP_TURN_OFF, "Authenticator or recovery code", "123456")
        confirm(TOTP_TURN_OFF).performClick()
        confirm(TOTP_TURN_OFF).assertIsNotEnabled().tapEvenIfDisabled()
        compose.awaitText("Too many attempts. Try again in 1 minute.")
        confirm(TOTP_TURN_OFF).assertIsNotEnabled()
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
        openForm(repo, TOTP_TURN_OFF, "Authenticator or recovery code", "123")
        confirm(TOTP_TURN_OFF).performClick()
        compose.awaitText("Enter the 6-digit code from your app or a recovery code.")
        confirm(TOTP_TURN_OFF).assertIsEnabled()
        api.assertNoUnmatchedRequests()
    }
    @Test fun aLostTurnOffThatHappenedShowsItIsOff() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        api.onMethod("auth/2fa/disable", "POST", "{}", statusCode = 503)
        api.onMethod("auth/refresh", "POST", "{}", statusCode = 503)
        openForm(api.repository(), TOTP_TURN_OFF, "Authenticator or recovery code", "a1b2c3d4")
        api.on("auth/2fa/status", """{"enabled":false}""")
        confirm(TOTP_TURN_OFF).performClick()
        compose.awaitText("Disabled.")
        compose.awaitText(TOTP_SETUP)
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
        compose.awaitText(TOTP_SETUP)
        compose.onNodeWithText(TOTP_SETUP).performClick()
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText("Continue").performClick()
        compose.waitUntil(5000) { started.isCompleted }
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1000)
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("Continue").assertIsEnabled()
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
        openForm(repo, TOTP_TURN_OFF, "Authenticator or recovery code", "123456")
        confirm(TOTP_TURN_OFF).performClick()
        compose.waitUntil(5000) { started.isCompleted }
        awaitChangeDeadline()
        confirm(TOTP_TURN_OFF).assertIsEnabled()
    }

}
