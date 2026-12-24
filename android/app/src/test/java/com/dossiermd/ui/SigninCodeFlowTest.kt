package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SigninCodeFlowTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var signedInModel: MainViewModel? = null
    @Before fun setup() { api = FakeApi().on("me", """{"id":"owner","email":"person@example.test","display_name":"Person","units":[]}""") }
    @After fun cleanup() {
        signedInModel?.let { it.onAppBackgrounded(); compose.clearSessionStore(it.repo.tokens) }
        api.stop()
        resetOpaqueSignIn()
    }

    private fun loggedOutModel(): MainViewModel {
        val repo = api.repository()
        compose.clearSessionStore(repo.tokens)
        val vm = testViewModel(repo)
        compose.waitForSessionCondition { vm.auth == AuthState.LoggedOut }
        return vm
    }

    @Test fun ownerMailActionUsesItsActionLabelAndExplainsCodeEntry() {
        api.on("auth/signin-link/request", "{}", statusCode = 202)
        val vm = loggedOutModel()
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("person@example.test")
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).performScrollTo().performClick()
        compose.onNodeWithText(GET_SIGNIN_CODE).performScrollTo().performClick()
        compose.onNodeWithText("Send code").performScrollTo().performClick()
        compose.awaitText(SIGNIN_CODE_SENT)
        Assert.assertEquals(1, api.requests.count { it == "POST auth/signin-link/request" })
        // The code is asked for on the same screen, right after the email was sent.
        compose.onNodeWithText("Sign-in code", substring = false).assertExists()
        compose.capture("login-email-code-light")
        // No sign-in request of either kind: the legacy route, or the OPAQUE start the app uses.
        Assert.assertTrue(api.requests.none {
            it == "POST auth/login" || it == "POST auth/opaque/login/start" || it == "POST auth/signin-link/exchange"
        })
    }

    @Test fun passwordDialogOwnerControlsRemainReachableAtLargeText() {
        api.on("auth/signin-link/exchange", """{"attempt_grant":"grant","expires_in":300}""")
        val repo = api.repository()
        compose.renderScreen(widthDp = 320, heightDp = 568, fontScale = 2f) { ChangePasswordDialog(repo) {} }
        exchange()
        compose.onNodeWithText("Authenticator or recovery code (if enabled)").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Save", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Cancel", substring = false).assertIsDisplayed()
        Assert.assertTrue(api.requests.none { it == "POST auth/change-password" })
    }

    private fun exchange() {
        compose.onNodeWithText("Enter sign-in code").performScrollTo().performClick()
        submitCode()
    }

    /** On the sign-in form a wait offers the code by itself. */
    private fun exchangeOnSignIn() {
        compose.onNodeWithText(GET_SIGNIN_CODE).performScrollTo().performClick()
        compose.onNodeWithText("I already have a code").performScrollTo().performClick()
        submitCode()
        // An accepted code goes back to the form, with the password still in it.
        compose.awaitText("Create account")
    }

    private fun submitCode() {
        compose.onNodeWithText("Sign-in code", substring = false).performScrollTo().performTextInput("00000-00000-00000-00000-000001")
        compose.onNodeWithText("Continue", substring = false).performScrollTo().performClick()
        compose.awaitText("Sign-in code accepted")
    }

    @Test fun copiedCodeBypassesOnlyPrimaryWaitAndStillRequiresEnrolledFactor() {
        api.on("auth/signin-link/exchange", """{"attempt_grant":"grant","expires_in":300}""")
        api.onOpaqueSignIn("retained-password", """{"totp_required":true,"challenge":"challenge"}""")
        api.on("auth/2fa/verify", """{"detail":"invalid code"}""", statusCode = 400)
        val vm = loggedOutModel()
        vm.authRetries.recordRetry("password", parseAuthRetry("120", null, System.currentTimeMillis() / 1_000.0))
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("person@example.test")
        compose.onNodeWithText("Password", substring = false).performTextInput("retained-password")
        compose.onNodeWithText("Sign in", substring = false).assertIsNotEnabled()
        exchangeOnSignIn()
        Assert.assertTrue(api.requests.none { it.startsWith("POST auth/opaque/login/") || it == "POST auth/login" })
        compose.onNodeWithText("Sign in", substring = false).performScrollTo().performClick()
        compose.awaitText("Authentication code")
        // The grant goes with the first step of the sign-in only: the server's ceremony carries the
        // admission on to the finish.
        Assert.assertTrue(api.requests.none { it == "POST auth/login" })
        val start = JsonParser.parseString(api.requestBodies.single { it.second == "auth/opaque/login/start" }.third).asJsonObject
        Assert.assertEquals(setOf("email", "ke1", "preauth_nonce", "attempt_grant"), start.keySet())
        val exchanged = JsonParser.parseString(api.requestBodies.single { it.second == "auth/signin-link/exchange" }.third).asJsonObject
        Assert.assertEquals("grant", start["attempt_grant"].asString)
        Assert.assertEquals(exchanged["preauth_nonce"].asString, start["preauth_nonce"].asString)
        Assert.assertEquals("person@example.test", start["email"].asString)
        val finish = JsonParser.parseString(api.requestBodies.single { it.second == "auth/opaque/login/finish" }.third).asJsonObject
        Assert.assertEquals(setOf("ceremony_id", "ke3"), finish.keySet())
        // The password never crosses the wire in any form the fixture could read back.
        Assert.assertTrue(api.requestBodies.none { it.third.contains("retained-password") })
        compose.onNodeWithText("Authentication code").performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Verify", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); api.requests.contains("POST auth/2fa/verify") }
        val factor = JsonParser.parseString(api.requestBodies.first { it.second == "auth/2fa/verify" }.third).asJsonObject
        Assert.assertFalse(factor.has("attempt_grant"))
        Assert.assertFalse(factor.has("preauth_nonce"))
        Assert.assertEquals("challenge", factor["challenge"].asString)
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); !vm.loggingIn }
        api.on("auth/2fa/verify", """{"access_token":"owner-access","refresh_token":"owner-refresh"}""")
            .on("me", com.google.gson.Gson().toJson(testSession().me.copy(email = "person@example.test")))
            .on("families/$FAMILY_ID/members", "[]")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", com.google.gson.Gson().toJson(com.dossiermd.data.UsageOut()))
        signedInModel = vm
        compose.onNodeWithText("Verify", substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); vm.auth is AuthState.LoggedIn && !vm.loggingIn }
        Assert.assertFalse(vm.signinCode.ready)
        Assert.assertNull(vm.twofaChallenge)
    }

    @Test fun acceptedCodeSurvivesTheServerKeyPromptAndARefusedOneSaysWhy() {
        api.onOpaqueSignIn("pw", "{}")
        com.dossiermd.security.VaultCustody.resetPinsForTest() // a phone that never saw this server
        api.onMethodResponse("auth/opaque/login/start", "POST") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(400).setHeader("Content-Type", "application/json")
                .setBody("""{"detail":"This sign-in proof is invalid or has expired."}""")
        }
        val vm = loggedOutModel()
        vm.authRetries.recordRetry("password", parseAuthRetry("120", null, System.currentTimeMillis() / 1_000.0))
        vm.signinCode.bind("person@example.test", "primary")
        vm.signinCode.accept(requireNotNull(vm.signinCode.begin()), com.dossiermd.data.AttemptGrantOut("grant", 300))
        vm.login("person@example.test", "pw")
        compose.waitForSessionCondition { vm.pendingServerPinCheck != null && !vm.loggingIn }
        Assert.assertTrue(api.requests.none { it == "POST auth/opaque/login/start" })
        vm.confirmPendingServerPin()
        compose.waitForSessionCondition { vm.loginError != null && !vm.loggingIn }
        val start = JsonParser.parseString(api.requestBodies.single { it.second == "auth/opaque/login/start" }.third).asJsonObject
        Assert.assertEquals("grant", start["attempt_grant"].asString)
        Assert.assertEquals("This sign-in proof is invalid or has expired.", vm.loginError)
    }

    @Test fun anAcceptedCodeSurvivesOpeningTheCodeScreenAgain() {
        api.on("auth/signin-link/exchange", """{"attempt_grant":"grant","expires_in":300}""")
        val vm = loggedOutModel()
        vm.authRetries.recordRetry("password", parseAuthRetry("120", null, System.currentTimeMillis() / 1_000.0))
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("person@example.test")
        exchangeOnSignIn()
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).performScrollTo().performClick()
        compose.onNodeWithText(GET_SIGNIN_CODE).performScrollTo().performClick()
        compose.awaitText("Create account")
        compose.onNodeWithText("Sign in", substring = false).assertIsEnabled()
        Assert.assertTrue(vm.signinCode.ready)
    }

    @Test fun correctingTheEmailKeepsTheTypedCode() {
        val vm = loggedOutModel()
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).performScrollTo().performClick()
        compose.onNodeWithText(GET_SIGNIN_CODE).performScrollTo().performClick()
        compose.onNodeWithText("I already have a code").performScrollTo().performClick()
        compose.onNodeWithText("Sign-in code", substring = false).performTextInput("00000-00000")
        compose.onNodeWithText("Email", substring = false).performTextInput("person@example.test")
        compose.waitForIdle()
        compose.onNodeWithText("Sign-in code", substring = false).assertExists()
        Assert.assertEquals("00000-00000", vm.signinCode.code)
    }

    @Test fun resetUsesPriorCodeOnlyInExplicitResetBody() {
        api.on("auth/request-reset", "null")
        val vm = loggedOutModel()
        vm.authRetries.recordRetry("reset", parseAuthRetry("120", null, System.currentTimeMillis() / 1_000.0))
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("person@example.test")
        compose.onNodeWithText("Forgot password?").performScrollTo().performClick()
        compose.onNodeWithText("Send reset link").assertIsNotEnabled()
        compose.onNodeWithText("Prior sign-in code (optional)").performScrollTo().performTextInput("00000-00000-00000-00000-000001")
        Assert.assertTrue(api.requests.none { it == "POST auth/request-reset" })
        compose.onNodeWithText("Email me a new reset link").performScrollTo().performClick()
        compose.awaitText("If that email has an account")
        val body = JsonParser.parseString(api.requestBodies.first { it.second == "auth/request-reset" }.third).asJsonObject
        Assert.assertEquals("00000000000000000000000001", body["prior_signin_code"].asString)
        Assert.assertFalse(body.has("attempt_grant"))
        Assert.assertFalse(vm.authRetries.canRetry("reset"))
    }

    @Test fun passwordDialogExchangesReauthWithoutSubmittingPassword() {
        api.on("auth/signin-link/exchange", """{"attempt_grant":"grant","expires_in":300}""")
        val repo = api.repository()
        compose.renderScreen { ChangePasswordDialog(repo) {} }
        exchange()
        val body = JsonParser.parseString(api.requestBodies.first { it.second == "auth/signin-link/exchange" }.third).asJsonObject
        Assert.assertEquals("reauth", body["stage"].asString)
        Assert.assertTrue(body["email"].asString.isNotBlank())
        Assert.assertTrue(api.requests.none { it == "POST auth/change-password" })
        compose.onNodeWithText("Current password").assertExists()
    }

    @Test fun reauthPasswordMutationSendsTheScopedGrantAndRetainsNonproofDraftOn429() {
        api.on("auth/signin-link/exchange", """{"attempt_grant":"grant","expires_in":300}""")
        api.onMethodResponse("auth/change-password", "POST") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(429).setHeader("Retry-After", "120")
                .setHeader("Content-Type", "application/json").setBody("{}")
        }
        val repo = api.repository()
        // A change is sent only from a saved session: its ID is sealed there first.
        kotlinx.coroutines.runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        compose.renderScreen { ChangePasswordDialog(repo) {} }
        compose.onNodeWithText("Current password").performTextInput("current-password")
        compose.onNodeWithText("New password").performTextInput("replacement-password")
        exchange()
        compose.onNodeWithText("Authenticator or recovery code (if enabled)").performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        val body = JsonParser.parseString(api.requestBodies.first { it.second == "auth/change-password" }.third).asJsonObject
        Assert.assertEquals("grant", body["attempt_grant"].asString)
        Assert.assertEquals("123456", body["totp_code"].asString)
        compose.onNodeWithText("Current password").assert(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.InputText, androidx.compose.ui.text.AnnotatedString("current-password")))
        compose.onNodeWithText("New password").assert(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.InputText, androidx.compose.ui.text.AnnotatedString("replacement-password")))
    }

    @Test fun canceledExchangeNeverEnablesThePasswordAttempt() {
        api.on("auth/signin-link/exchange", """{"attempt_grant":"late-grant","expires_in":300}""", bodyDelayMs = 800)
        val vm = loggedOutModel()
        vm.authRetries.recordRetry("password", parseAuthRetry("120", null, System.currentTimeMillis() / 1_000.0))
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("person@example.test")
        compose.onNodeWithText("Password", substring = false).performTextInput("retained-password")
        compose.onNodeWithText(GET_SIGNIN_CODE).performScrollTo().performClick()
        compose.onNodeWithText("I already have a code").performScrollTo().performClick()
        compose.onNodeWithText("Sign-in code", substring = false).performScrollTo().performTextInput("00000-00000-00000-00000-000001")
        compose.onNodeWithText("Continue", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Continue", substring = false).assertIsNotEnabled()
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); api.requests.contains("POST auth/signin-link/exchange") }
        compose.onNodeWithContentDescription("Back").performClick()
        val canceledAt = System.nanoTime()
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); System.nanoTime() - canceledAt > 1_000_000_000L }
        compose.runOnIdle { Assert.assertFalse(vm.signinCode.ready) }
        compose.onNodeWithText("Sign in", substring = false).assertIsNotEnabled()
        Assert.assertEquals(1, api.requests.count { it == "POST auth/signin-link/exchange" })
    }

    @Test fun rejectedAccountNonceOrStageLeavesThePasswordFlowUnsignedIn() {
        api.on("auth/signin-link/exchange", """{"detail":"Sign-in proof unavailable"}""", statusCode = 400)
        val vm = loggedOutModel()
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("different@example.test")
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).performScrollTo().performClick()
        compose.onNodeWithText(GET_SIGNIN_CODE).performScrollTo().performClick()
        compose.onNodeWithText("I already have a code").performScrollTo().performClick()
        compose.onNodeWithText("Sign-in code", substring = false).performScrollTo().performTextInput("00000-00000-00000-00000-000001")
        compose.onNodeWithText("Continue", substring = false).performScrollTo().performClick()
        compose.awaitText("That sign-in code couldn't be used")
        Assert.assertFalse(vm.signinCode.ready)
        Assert.assertNull(vm.twofaChallenge)
        Assert.assertTrue(api.requests.none {
            it == "POST auth/login" || it == "POST auth/opaque/login/start" || it == "POST auth/2fa/verify"
        })
        compose.onNodeWithText("different@example.test").assertExists()
    }
}
