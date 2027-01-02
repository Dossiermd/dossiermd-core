package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.isToggleable
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.OpaqueRegisterFinishIn
import com.dossiermd.data.PendingSignup
import com.dossiermd.security.TnoCrypto
import com.dossiermd.ui.theme.ThemeMode
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AuthRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi() }
    @After fun stop() { resetOpaqueSignIn(); api.stop() }
    private fun login(name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) { LoginScreen(vm) }
        compose.shows("DossierMD")
        compose.capture(name)
    }
    @Test fun loginLight() = login("screen-login-redesign")
    @Test fun loginDark() = login("screen-login-redesign-dark", ThemeMode.DARK)
    @Test fun loginEnlarged() {
        login("screen-login-redesign-large-text", scale = 2f)
        compose.onNodeWithText("Server: ", substring = true).performScrollTo()
        compose.capture("screen-login-redesign-large-text-footer")
    }
    @Test fun stepsDark() {
        login("screen-login-redesign-dark", ThemeMode.DARK)
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).performScrollTo().performClick()
        compose.capture("login-other-ways-dark")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithTag("server.line").performScrollTo().performClick()
        compose.capture("login-server-dark")
    }
    @Test fun signUpDark() {
        api.on("auth/account-policy", policy)
        login("screen-login-redesign-dark", ThemeMode.DARK)
        compose.onNodeWithText("Create account", substring = false).performScrollTo().performClick()
        compose.awaitText("Your name")
        compose.capture("signup-form-dark")
    }
    private val policy = """{"minimum_age":16,"terms_version":"t1","privacy_version":"p1","health_consent_version":"h1",""" +
        """"age_statement":"I am 16 or older","terms_statement":"I agree to the terms","health_consent_statement":"I consent to health data"}"""

    private fun pendingSignup() = PendingSignup(
        email = "new@example.test", needsCode = true,
        finishIn = OpaqueRegisterFinishIn(
            ceremony_id = "c-1", opaque_record = "r", pub_user_kem = "k", pub_user_sign = "s",
            wrapped_user_keys = "w", pub_vault = "v", pub_vault_private = "vp", wrapped_vk = "wv",
            recovery_wrapped = "rw", kc_std = "a", kc_priv = "b",
        ),
        bundle = TnoCrypto.VaultKeyBundle(familyId = "fam-1", keyEpoch = 1, dkStandard = ByteArray(32) { 7 }),
        recoveryPhrase = "alpha bravo", epoch = null,
    )

    /** The phone's Back leaves the app at a step that waits for an emailed code; only the screen's
     *  own controls discard it. */
    @Test fun thePhonesBackKeepsTheSignUpThatWaitsForItsCode() {
        api.on("auth/account-policy", policy)
        val vm = testViewModel(api.repository())
        vm.openSignup()
        val step = pendingSignup()
        vm.signupPending = step
        lateinit var back: androidx.activity.OnBackPressedDispatcher
        compose.renderScreen {
            back = androidx.activity.compose.LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            LoginScreen(vm)
        }
        compose.awaitText("Check your email")
        compose.runOnIdle { back.onBackPressed() }
        compose.waitForIdle()
        assertSame(step, vm.signupPending)
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Create your space")
        assertNull(vm.signupPending)
    }

    @Test fun thePhonesBackKeepsTheSignInCodeStepThatWaitsForItsCode() {
        val vm = testViewModel(api.repository())
        lateinit var back: androidx.activity.OnBackPressedDispatcher
        compose.renderScreen {
            back = androidx.activity.compose.LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            LoginScreen(vm)
        }
        compose.awaitText(OTHER_WAYS_TO_SIGN_IN)
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).performScrollTo().performClick()
        compose.onNodeWithText(GET_SIGNIN_CODE).performClick()
        compose.awaitText("I already have a code")
        compose.onNodeWithText("I already have a code").performClick()
        compose.awaitText("Sign-in code")
        compose.runOnIdle { back.onBackPressed() }
        compose.waitForIdle()
        compose.onNodeWithText("Sign-in code").assertExists()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText(OTHER_WAYS_TO_SIGN_IN)
    }

    /** The link never lies over the Password label on a narrow phone with the largest text. */
    @Test fun forgotPasswordClearsTheLabelAtTheLargestText() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 360, fontScale = 2f) { LoginScreen(vm) }
        compose.awaitText("Forgot password?")
        val link = compose.onNodeWithText("Forgot password?").fetchSemanticsNode().boundsInRoot
        val field = compose.onNodeWithText("Password", useUnmergedTree = true).fetchSemanticsNode().boundsInRoot
        assertFalse(link.overlaps(field))
    }

    /** After a rotation the form is blank again, so its first page is what the refusal comes back to. */
    @Test fun aRefusedSignUpSaysWhyOnTheFirstPage() {
        api.on("auth/account-policy", policy)
        val vm = testViewModel(api.repository())
        vm.openSignup()
        val step = pendingSignup()
        vm.signupPending = step
        vm.signupFinishFailure = SignupFinishFailure(step, retrofit2.HttpException(retrofit2.Response.error<Any>(400,
            """{"detail":{"code":"signup_unavailable","message":"Start again, please."}}""".toResponseBody("application/json".toMediaType()))))
        compose.renderScreen { LoginScreen(vm) }
        compose.awaitText("Create your space")
        compose.awaitText("Start again, please.")
    }

    /** "Create account" opens the sign-up form with the server's live terms. */
    @Test fun createAccountOpensTheFormWithTheLiveTerms() {
        api.on("auth/account-policy", policy)
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Create account", substring = false).performScrollTo().performClick()
        compose.awaitText("Your name")
        assertTrue(vm.signupOpen)
        assertNull(vm.loginError)
        compose.capture("signup-form-light")
        compose.onNodeWithText("Your name").performTextInput("Maya")
        compose.onNodeWithText("What should we call your space?").performTextInput("The Ellisons")
        compose.onNodeWithTag("signup.next").assertIsNotEnabled()
        compose.onNodeWithText("Country").performClick()
        compose.onNodeWithText("Search").performTextInput("Switz")
        compose.onNodeWithText("Switzerland").performClick()
        compose.onNodeWithTag("signup.next").performScrollTo().performClick()
        compose.onNodeWithText("I agree to the terms").assertExists()
        compose.capture("signup-sign-in-light")
        // Back keeps what was typed.
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("The Ellisons").assertExists()
        assertTrue(compose.onAllNodesWithText("Creating an account isn't available", substring = true).fetchSemanticsNodes().isEmpty())
    }

    /** A filled sign-up form, sent to a server this phone has never seen: the key prompt is open. */
    private fun signUpAtTheKeyPrompt(): MainViewModel {
        api.onOpaqueSignIn("pw", "{}").on("auth/account-policy", policy)
            .onMethodResponse("auth/opaque/register/start", "POST") { okhttp3.mockwebserver.MockResponse().setResponseCode(500) }
        com.dossiermd.security.VaultCustody.resetPinsForTest()
        val vm = testViewModel(api.repository())
        vm.openSignup()
        compose.renderScreen { LoginScreen(vm) }
        compose.awaitText("Your name")
        compose.onNodeWithText("Your name").performTextInput("Maya")
        compose.onNodeWithText("What should we call your space?").performTextInput("The Ellisons")
        compose.onNodeWithText("Country").performClick()
        compose.onNodeWithText("Search").performTextInput("Switz")
        compose.onNodeWithText("Switzerland").performClick()
        compose.onNodeWithTag("signup.next").performScrollTo().performClick()
        compose.awaitText("How you'll sign in")
        compose.onNodeWithText("Email", substring = false).performTextInput("maya@example.test")
        compose.onNodeWithText("Password", substring = false).performTextInput("Violet-Tundra-Kettle-92")
        repeat(3) { compose.onAllNodes(isToggleable())[it].performScrollTo().performClick() }
        compose.onNodeWithTag("signup.submit").performScrollTo().performClick()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); vm.pendingServerPinCheck != null }
        assertTrue(vm.signupOpen)
        assertTrue(api.requests.none { "register" in it })
        return vm
    }

    /** The server-key prompt closed the form, so everything typed was lost and had to be entered again. */
    @Test fun signUpKeepsTheFormDuringTheServerKeyPromptAndThenSendsIt() {
        signUpAtTheKeyPrompt()
        compose.onNodeWithText("Trust and continue").performClick()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); api.requests.any { it == "POST auth/opaque/register/start" } }
        compose.onNodeWithText("maya@example.test").assertExists()
    }

    @Test fun signUpSaysWhyTheServerKeysCouldNotBeConfirmed() {
        val vm = signUpAtTheKeyPrompt()
        // Another key was saved for this server while the prompt was open.
        com.dossiermd.security.VaultCustody.confirmServerKeyPin(vm.pendingServerPinCheck!!.origin,
            com.dossiermd.security.TnoCrypto.b64uEncode(ByteArray(32) { 7 }), null,
            androidx.test.core.app.ApplicationProvider.getApplicationContext())
        compose.onNodeWithText("Trust and continue").performClick()
        compose.awaitText(com.dossiermd.security.VaultCustody.PIN_MISMATCH_MESSAGE)
        assertTrue(api.requests.none { "register" in it })
    }

    /** Its answer would send a form that is no longer there. */
    @Test fun theServerKeyPromptGoesWithTheSignUpForm() {
        val vm = signUpAtTheKeyPrompt()
        compose.runOnIdle { vm.closeSignup() }
        compose.waitForIdle()
        assertNull(vm.pendingServerPinCheck)
    }

    /** Scrolling down to Continue must not open the next page part-way down. */
    @Test fun theSecondSignUpPageOpensAtItsTop() {
        api.on("auth/account-policy", policy)
        val vm = testViewModel(api.repository())
        vm.openSignup()
        compose.renderScreen(heightDp = 480, fontScale = 2f) { LoginScreen(vm) }
        compose.awaitText("Your name")
        compose.onNodeWithText("Your name").performTextInput("Maya")
        compose.onNodeWithText("What should we call your space?").performScrollTo().performTextInput("The Ellisons")
        compose.onNodeWithContentDescription("Country picker").performScrollTo().performClick()
        compose.onNodeWithText("Search").performTextInput("Switz")
        compose.onNodeWithText("Switzerland").performClick()
        compose.onNodeWithTag("signup.next").performScrollTo().performClick()
        compose.awaitText("How you'll sign in")
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
    }

    /** A server that takes invitations only says so, and asks for nothing. */
    @Test fun aClosedServerShowsItsMessageInsteadOfTheForm() {
        api.on("auth/account-policy", policy.dropLast(1) + ""","signup_closed_message":"This server takes invitations only."}""")
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Create account", substring = false).performScrollTo().performClick()
        compose.awaitText("This server takes invitations only.")
        assertTrue(compose.onAllNodesWithText("Your name").fetchSemanticsNodes().isEmpty())
        compose.settleFakeApi()
        assertTrue("nothing registers: ${api.requests}", api.requests.none { "register" in it })
    }

    private fun refusal(status: Int, body: String) = retrofit2.HttpException(
        retrofit2.Response.error<Any>(status, okhttp3.ResponseBody.create("application/json".toMediaType(), body)),
    )

    /** Each refusal reads by `detail.code`: a wrong code keeps the step, a spent
     *  sign-up goes back to the form, and changed terms are read again. */
    @Test fun signUpRefusalsMapByCode() {
        val wrongCode = signUpFailure(refusal(400, """{"detail":{"code":"code_invalid","message":"x"}}"""), atCodeStep = true)
        assertFalse(wrongCode.restart)
        assertNotNull(wrongCode.message)
        val spent = signUpFailure(refusal(400, """{"detail":{"code":"signup_unavailable","message":"Start again."}}"""), atCodeStep = true)
        assertEquals("Start again.", spent.message)
        assertTrue(spent.restart)
        val changed = signUpFailure(refusal(400, """{"detail":{"code":"account_policy_changed","message":"Terms changed."}}"""), atCodeStep = false)
        assertTrue(changed.reloadPolicy)
        assertEquals(SIGNUP_FAILED, signUpFailure(refusal(409, """{}"""), atCodeStep = false).message)
        for (keys in listOf(com.dossiermd.security.VaultCustody.ServerKeyPinMismatchException(), com.dossiermd.data.DeviceClockWrongException()))
            assertEquals(keys.message, signUpFailure(keys, atCodeStep = false).message)
    }
    @Test fun authErrorCopyOnlyMapsKnownStatuses() {
        assertEquals(INVALID_SIGNIN, authErrorMessage("HTTP 401 Client Error"))
        assertEquals("Too many attempts. Try again in 1 minute.", authErrorMessage("HTTP 429 Too Many Requests"))
        assertEquals("Server unavailable", authErrorMessage("Server unavailable"))
        assertEquals("HTTP 4010", authErrorMessage("HTTP 4010"))
    }
    @Test fun loginFailureKeepsCredentialsAndShowsActualError() {
        // The app signs in with OPAQUE and never posts to the legacy auth/login: DossierMD's 401
        // comes back from the step that would have answered with the tokens.
        api.onOpaqueSignIn("fixture-password") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(401)
                .setHeader("Content-Type", "application/json").setBody("{}")
        }
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("maya@example.com")
        compose.onNodeWithText("Password", substring = false).performTextInput("fixture-password")
        compose.onNodeWithText("Sign in", substring = false).performClick()
        compose.awaitText(INVALID_SIGNIN)
        compose.shows("maya@example.com")
        compose.capture("screen-login-redesign-error")
        assertNull(vm.twofaChallenge)
        assertTrue(api.requests.contains("POST auth/opaque/login/finish"))
    }
    /**
     * Signing in ran its POST (then `auth/login`, now the OPAQUE finish) with no
     * deadline and no way out. Sign in,
     * the recovery-phrase link and "Forgot password?" stayed disabled for as long as the network
     * took. While a sign-in is in flight the screen now offers Cancel, and Cancel gives the form
     * back at once. The 9 s body delay keeps the POST on the wire for the whole test.
     */
    @Test fun aStalledSignInReleasesTheScreenAndOffersCancel() {
        api.onOpaqueSignIn("fixture-password") {
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"access_token":"fixture-access","refresh_token":"fixture-refresh"}""")
                .setBodyDelay(9_000, java.util.concurrent.TimeUnit.MILLISECONDS)
        }
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("maya@example.com")
        compose.onNodeWithText("Password", substring = false).performTextInput("fixture-password")
        compose.onNodeWithText("Sign in", substring = false).performClick()
        // The round reads the token store before it posts; its resumption is queued on the paused
        // Robolectric main looper, so idle it while waiting for the POST to go out.
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); api.requests.contains("POST auth/opaque/login/finish") }
        compose.onNodeWithText("Cancel", substring = false).assertIsDisplayed().performClick()
        compose.runOnIdle { assertFalse("Cancel must give the sign-in form back", vm.loggingIn) }
        compose.onNodeWithText("Sign in", substring = false).assertIsEnabled()
        compose.onNodeWithText("Forgot password?", substring = false).assertIsEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertDoesNotExist()
        compose.shows("maya@example.com")
    }
    @Test fun twoFactorKeepsRecoveryCodeAndBack() {
        val vm = testViewModel(api.repository())
        vm.twofaChallenge = "fixture-challenge"
        compose.renderScreen(fontScale = 2f) { LoginScreen(vm) }
        compose.shows("or a recovery code")
        compose.capture("screen-login-redesign-twofactor-large-text")
        compose.onNodeWithContentDescription("Back").performClick()
        assertNull(vm.twofaChallenge)
        compose.shows("Password")
    }
    private fun pin(name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) { PinLockScreen(vm) }
        compose.shows("Enter your PIN to continue.")
        compose.onNodeWithText("Duress", substring = true).assertDoesNotExist()
        compose.capture(name)
    }
    @Test fun pinLight() = pin("screen-pin-lock-redesign")
    @Test fun pinDark() = pin("screen-pin-lock-redesign-dark", ThemeMode.DARK)
    @Test fun pinEnlarged() = pin("screen-pin-lock-redesign-large-text", scale = 2f)
    @Test fun biometricFallbackExplainsCost() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(fontScale = 2f) { BiometricLockScreen(vm) }
        compose.capture("screen-biometric-lock-redesign-large-text")
        compose.onNodeWithText("Use password instead", substring = false).performScrollTo().performClick()
        compose.shows("deletes the offline")
        compose.onNodeWithText("Sign out", substring = false).assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsDisplayed()
        compose.captureDialog("screen-biometric-password-confirm-large-text")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.shows("Unlock with your fingerprint")
    }
    @Test fun biometricPasswordConfirmationDarkKeepsExplicitCostAndCancel() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK) { BiometricLockScreen(vm) }
        compose.onNodeWithText("Use password instead", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Sign in with password?").assertIsDisplayed()
        compose.onNodeWithText("deletes the offline", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Sign out", substring = false).assertIsDisplayed().assertIsEnabled()
        compose.captureDialog("biometric-password-confirm-dark-primary")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("Sign in with password?").assertDoesNotExist()
        compose.shows("Unlock with your fingerprint")
        assertTrue(api.requests.isEmpty())
    }
    @Test fun pinSetupNormalMatchesDuressDisclosure() {
        var saved: Pair<String, String?>? = null
        compose.renderScreen { PinSetupDialog({}, { a, b -> saved = a to b }) }
        compose.onNodeWithText("PIN", substring = false).performTextInput("123456")
        compose.onNodeWithText("Confirm PIN", substring = false).performTextInput("123456")
        compose.shows("A filler blob is stored either way, so what's on disk never reveals whether a duress PIN is armed.")
        val duressField = compose.onNodeWithText("Duress PIN (optional)", substring = false).fetchSemanticsNode().boundsInRoot
        val explanation = compose.onNodeWithText("Entering it opens an empty", substring = true).fetchSemanticsNode().boundsInRoot
        assertTrue("Duress explanation follows its field", duressField.top < explanation.top)
        compose.captureDialog("screen-pin-setup-redesign")
        assertNull(saved)
    }
    @Test fun pinSetupValidatesAndPreservesOptionalDuress() {
        var saved: Pair<String, String?>? = null
        compose.renderScreen(fontScale = 2f) { PinSetupDialog({}, { a, b -> saved = a to b }) }
        compose.captureDialog("screen-pin-setup-redesign-large-text")
        compose.onNodeWithText("A filler blob is stored either way", substring = true).performScrollTo()
        compose.shows("A filler blob is stored either way, so what's on disk never reveals whether a duress PIN is armed.")
        compose.onNodeWithText("Turn on PIN lock", substring = false).performClick()
        // Six, not four: a 4-digit PIN is exhaustible through the app's own UI in 1-3 hours.
        // The UNLOCK screen still accepts four.
        compose.shows("Use at least 6 digits.")
        assertNull(saved)
        compose.onNodeWithText("PIN", substring = false).performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Confirm PIN", substring = false).performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Turn on PIN lock", substring = false).performClick()
        assertEquals("123456" to null, saved)
    }
}
