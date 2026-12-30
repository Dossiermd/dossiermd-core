package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.PasskeyCreateRefused
import com.dossiermd.data.StepUpPasskeys
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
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
class SignInProtectionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val key = """{"id":"pk-1","name":"Android phone","created_at":"2026-12-01T10:00:00Z","last_used_at":null}"""

    @Before fun setup() {
        api = FakeApi().strict().on("auth/2fa/status", """{"enabled":false,"has_passkey":false}""").on("auth/passkeys", "[]")
            .onMethod("auth/passkeys/register/begin", "POST", """{"challenge":"abc"}""")
            .onMethod("auth/passkeys/register/complete", "POST", key, statusCode = 201)
        kotlinx.coroutines.runBlocking { api.repository().tokens.save(com.dossiermd.data.NativeRefreshFixtures.pair()) }
    }
    @After fun cleanup() {
        HiddenShell.unmount()
        com.dossiermd.data.ApiEnvironment.init(null)
        kotlinx.coroutines.runBlocking { api.repository().tokens.clear() }
        api.stop()
    }

    private var changes = 0
    private fun render(passkeys: StepUpPasskeys, blocked: String? = null, me: com.dossiermd.data.Me = testSession().me) = compose.renderScreen {
        Column { PasskeySettings(api.repository(), me, FAMILY_ID, passkeys, onChanged = { changes++ }, blocked = blocked) }
    }
    private fun add() {
        compose.awaitText(PASSKEY_ADD)
        compose.onNodeWithText(PASSKEY_ADD).performClick()
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText("Continue").performClick()
    }

    @Test fun addingAPasskeyConfirmsThePasswordThenAsksThePhone() {
        var options: String? = null
        render(StepUpPasskeys(creator = { options = it; """{"id":"new","type":"public-key"}""" }) { null })
        compose.awaitText(PASSKEY_ADD)
        api.on("auth/passkeys", "[$key]")
        add()
        compose.awaitText("Android phone")
        compose.onNodeWithText("Current password").assertDoesNotExist()
        assertTrue(options!!.contains("challenge"))
        assertEquals(1, changes)
        assertEquals(1, api.requests.count { it == "POST auth/passkeys/register/complete" })
    }

    /** The passkey was saved: the page says so even when the list can't be read afterwards. */
    @Test fun anAddedPasskeyIsConfirmedUntilTheListShowsIt() {
        render(StepUpPasskeys(creator = { """{"id":"new","type":"public-key"}""" }) { null })
        compose.awaitText(PASSKEY_ADD)
        api.on("auth/passkeys", "{}", statusCode = 503)
        add()
        compose.awaitText(PASSKEY_LIST_FAILED)
        compose.onNodeWithText(PASSKEY_ADDED).assertExists()
        api.on("auth/passkeys", "[$key]")
        compose.onNodeWithText("Retry").performClick()
        compose.awaitText("Android phone")
        compose.onNodeWithText(PASSKEY_ADDED).assertDoesNotExist()
    }

    /** With a passkey already there, the page says which passkey is asked for and which one is made. */
    @Config(qualifiers = "w412dp-h900dp-xhdpi")
    @Test fun anotherPasskeyIsConfirmedWithTheOneAlreadyThere() {
        com.dossiermd.data.ApiEnvironment.set(ApiEnv.PROD_EU)
        api.on("auth/2fa/status", """{"enabled":false,"has_passkey":true}""").on("auth/passkeys", "[$key]")
        val session = testSession().let { it.copy(me = it.me.copy(mfa_enrolled = true)) }
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen { DossierMDTheme(mode = ThemeMode.DARK) { androidx.compose.material3.Surface { SignInProtectionScreen(vm, session) } } }
        compose.awaitText(PASSKEY_ADD_ANOTHER)
        compose.awaitText(TOTP_SETUP)
        compose.onNodeWithText(PASSKEY_ADD).assertDoesNotExist()
        compose.onNodeWithText("On").assertDoesNotExist()
        compose.capture("sign-in-protection-has-passkey")
        compose.onNodeWithText(PASSKEY_ADD_ANOTHER).performClick()
        compose.awaitText(PASSKEY_ADD_NOTE)
        compose.onNodeWithText(REAUTH_PASSKEY_NOTE).assertDoesNotExist()
        compose.capture("sign-in-protection-another-passkey")
    }

    @Test fun closingThePhonesPromptKeepsTheFormAndShowsNoError() {
        var asked = false
        render(StepUpPasskeys(creator = { asked = true; null }) { null })
        add()
        compose.waitUntil(5000) { asked }
        compose.onNodeWithText("Continue").performClick()
        compose.onNodeWithText(PASSKEY_CREATE_FAILED).assertDoesNotExist()
        assertFalse(api.requests.contains("POST auth/passkeys/register/complete"))
        assertEquals(0, changes)
    }

    @Test fun aPhoneThatCannotSaveOneSaysWhy() {
        render(StepUpPasskeys(creator = { throw PasskeyCreateRefused(PASSKEY_NO_PROVIDER) }) { null })
        add()
        compose.awaitText(PASSKEY_NO_PROVIDER)
    }

    @Test fun removingAPasskeyAsksForThePasswordAndTheAuthenticatorCode() {
        api.on("auth/2fa/status", """{"enabled":true,"has_passkey":true}""").on("auth/passkeys", "[$key]")
            .onMethod("auth/passkeys/pk-1", "DELETE", "", statusCode = 204)
        render(StepUpPasskeys { null })
        compose.awaitText("Android phone")
        compose.onNodeWithContentDescription("Remove Android phone").performClick()
        compose.awaitText(PASSKEY_REMOVE_BODY)
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText("Remove passkey").assertIsNotEnabled()
        compose.onNodeWithText("Authentication code").performTextInput("123456")
        compose.onNodeWithText("Remove passkey").performClick()
        compose.awaitText(PASSKEY_REMOVED)
        assertEquals(1, api.requests.count { it == "DELETE auth/passkeys/pk-1" })
        assertEquals(1, changes)
    }

    @Test fun aRemovalWithALostAnswerReadsTheListAgain() {
        api.on("auth/2fa/status", """{"enabled":false,"has_passkey":true}""").on("auth/passkeys", "[$key]")
            .onMethod("auth/passkeys/pk-1", "DELETE", "{}", statusCode = 503)
        render(StepUpPasskeys { null })
        compose.awaitText("Android phone")
        compose.onNodeWithContentDescription("Remove Android phone").performClick()
        compose.awaitText(PASSKEY_REMOVE_BODY)
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        api.on("auth/passkeys", "[]")
        compose.onNodeWithText("Remove passkey").performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("Cancel").performClick()
        // The old list stays on screen until the new read lands.
        compose.waitUntil(5000) { compose.onAllNodesWithText("Android phone").fetchSemanticsNodes().isEmpty() }
        compose.awaitText(PASSKEY_ADD)
        assertEquals(1, changes)
    }

    @Test fun thePasskeyIsSentOnlyOnceTheAppIsUnlockedAgain() {
        render(StepUpPasskeys(creator = { HiddenShell.mount(true); """{"id":"new"}""" }) { null })
        add()
        compose.waitUntil(5000) { HiddenShell.hidden }
        compose.waitForIdle()
        assertFalse(api.requests.contains("POST auth/passkeys/register/complete"))
        HiddenShell.unmount()
        compose.waitUntil(5000) { "POST auth/passkeys/register/complete" in api.requests }
    }

    @Test fun theScreenBelongsToMore() = assertEquals(MORE_ROUTE, tabOwning(Dest.SignInProtection.route))

    @Test fun whereThePhoneCantUseOneItSaysSoInsteadOfOfferingIt() {
        render(StepUpPasskeys { null }, blocked = PASSKEY_OWN_SERVER)
        compose.awaitText(PASSKEY_OWN_SERVER)
        compose.onNodeWithText(PASSKEY_ADD).assertDoesNotExist()
    }

    @Test fun passkeysNeedAHostedRegionAndAndroid14() {
        val region = ApiEnv.REGIONS.first()
        assertNull(passkeyBlockedReason(region, 34))
        assertEquals(PASSKEY_OLD_ANDROID, passkeyBlockedReason(region, 33))
        for (env in ApiEnv.entries - ApiEnv.REGIONS.toSet()) assertEquals(PASSKEY_OWN_SERVER, passkeyBlockedReason(env, 36))
    }

    @Test fun anUnreadStatusNeverSaysAFactorIsOff() {
        api.on("auth/2fa/status", "{}", statusCode = 500)
        compose.renderScreen { SignInProtectionCard(api.repository(), offline = false) {} }
        compose.waitUntil(5000) { api.requests.isNotEmpty() }
        compose.waitForIdle()
        compose.onNodeWithText("Not set up").assertDoesNotExist()
    }

    /** The whole screen, from Today's card to the step that opens the authenticator app. */
    @Config(qualifiers = "w412dp-h900dp-xhdpi")
    @Test fun theScreenLeadsFromTheTwoChoicesIntoOneStepAtATime() {
        com.dossiermd.data.ApiEnvironment.set(ApiEnv.PROD_EU)
        api.onMethod("auth/2fa/setup", "POST", """{"secret":"EXAMPLEKEY234567","uri":"otpauth://totp/DossierMD?secret=EXAMPLEKEY234567"}""")
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { DossierMDTheme(mode = ThemeMode.LIGHT) { androidx.compose.material3.Surface { SignInProtectionScreen(vm, testSession()) } } }
        compose.awaitText(PASSKEY_ADD)
        compose.awaitText(TOTP_SETUP)
        compose.capture("sign-in-protection")
        compose.onNodeWithText(TOTP_SETUP).performClick()
        compose.awaitText(TOTP_STEP_PASSWORD)
        compose.onNodeWithText(PASSKEY_TITLE).assertDoesNotExist()
        compose.onNode(hasText("Current password") and hasSetTextAction()).performTextInput("pw")
        compose.onNodeWithText("Continue").performClick()
        compose.awaitText(TOTP_OPEN_APP)
        compose.capture("sign-in-protection-authenticator-app")
        compose.onNodeWithText(TOTP_ADDED).performClick()
        compose.awaitText(TOTP_STEP_CODE)
        compose.capture("sign-in-protection-code")
    }
}
