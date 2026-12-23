package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.unit.toSize
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiEnv
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LoginRecoveryParityTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi() }
    @After fun cleanup() { resetOpaqueSignIn(); api.stop() }
    @Test fun normalLoginKeepsFieldActionHierarchyAndBottomReassurance() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 892) { LoginScreen(vm) }
        // Where each control is LAID OUT, not the part of it the window shows.
        fun laidOut(text: String, substring: Boolean = false) =
            compose.onNodeWithText(text, substring = substring).fetchSemanticsNode().let {
                androidx.compose.ui.geometry.Rect(it.positionInRoot, androidx.compose.ui.unit.IntSize(it.size.width, it.size.height).toSize())
            }
        val email = laidOut("Email")
        val password = laidOut("Password")
        val signIn = laidOut("Sign in")
        val createAccount = laidOut("Create account")
        val otherWays = laidOut(OTHER_WAYS_TO_SIGN_IN)
        val footer = laidOut("Server: ", substring = true)
        Assert.assertTrue(email.bottom <= password.top && password.bottom <= signIn.top)
        Assert.assertTrue(signIn.bottom <= createAccount.top && createAccount.bottom <= otherWays.top)
        Assert.assertTrue(otherWays.bottom < footer.top)
        // The less common ways in have their own screen, and the whole form fits this phone.
        for (way in listOf(USE_RECOVERY_PHRASE, GET_SIGNIN_CODE, USE_SECRET_KEY)) compose.onNodeWithText(way).assertDoesNotExist()
        Assert.assertTrue("the footer fits: $footer", footer.bottom <= compose.onRoot().fetchSemanticsNode().size.height)
        compose.capture("login-reference-layout-light")
    }
    @Test fun recoveryUsesSelectedRegionWithoutSubmittingCredentials() {
        var opened: String? = null
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm, onOpenRecovery = { opened = it }) }
        compose.onNodeWithText("Email").performTextInput("maya@example.com")
        compose.onNodeWithText("Password").performTextInput("retained-password")
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).performScrollTo().performClick()
        compose.capture("login-other-ways-light")
        compose.onNodeWithText(USE_RECOVERY_PHRASE).performScrollTo().performClick()
        compose.onNodeWithText("Your browser opens", substring = true).assertExists()
        compose.capture("login-recovery-handoff")
        compose.onNodeWithText("Continue in browser", substring = false).performClick()
        Assert.assertEquals(loginRecoveryUrl(vm.apiEnv), opened)
        compose.onNodeWithText("maya@example.com").assertExists()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
        // Each official server's recovery page is its own origin + /recover (the hosts live in Environments.kt).
        for (env in ApiEnv.REGIONS) {
            Assert.assertEquals("https://${java.net.URI(env.baseUrl).host}/recover", loginRecoveryUrl(env))
        }
    }
    @Test fun theSecretKeyFieldIsShownOnlyWhenAskedFor() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText(SECRET_KEY_FIELD_LABEL).assertDoesNotExist()
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).performScrollTo().performClick()
        compose.onNodeWithText(USE_SECRET_KEY).performClick()
        compose.onNodeWithText(SECRET_KEY_FIELD_LABEL).performScrollTo().assertIsDisplayed()
    }
    @Test fun signInWithEmptyFieldsSaysWhatIsMissingAndSendsNothing() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Sign in", substring = false).performClick()
        compose.onNodeWithText("Enter your email and password.").assertExists()
        Assert.assertFalse(vm.loggingIn)
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }
    /** ADR-0066: the warning stands on the sign-in form, where the password is typed. */
    @Test fun anOwnServerIsNamedWithItsWarningOnTheForm() {
        val before = com.dossiermd.data.ApiEnvironment.current
        com.dossiermd.data.ApiEnvironment.setCustom("https://health.example.org/api/")
        try {
            val vm = testViewModel(api.repository())
            compose.renderScreen { LoginScreen(vm) }
            compose.onNodeWithText("health.example.org", substring = true).assertExists()
            compose.onNodeWithText(com.dossiermd.data.ServerAddressCopy.trust_warning).assertExists()
            compose.capture("login-own-server-light")
        } finally {
            com.dossiermd.data.ApiEnvironment.set(before)
        }
    }
    @Test fun serverChoiceHasItsOwnScreen() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithTag("server.line").performScrollTo().performClick()
        for (region in ApiEnv.REGIONS) compose.onNodeWithText(region.label).assertIsDisplayed()
        compose.onNodeWithTag("server.own").assertIsDisplayed()
        compose.onNodeWithText("Version ", substring = true).assertExists()
        compose.capture("login-server-light")
        compose.onNodeWithText("Done").performClick()
        compose.onNodeWithText("Password", substring = false).assertExists()
    }
    @Test fun rejectedResetKeepsDraftAndShowsTruthfulRetryAtLargeText() {
        api.on("auth/request-reset", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) { LoginScreen(vm) }
        compose.onNodeWithText("Email").performTextInput("maya@example.com")
        compose.onNodeWithText("Password").performTextInput("retained-password")
        compose.onNodeWithText("Forgot password?").performScrollTo().performClick()
        compose.onNodeWithText("Send reset link").performScrollTo().performClick()
        compose.awaitText("Couldn't request a reset link.")
        compose.onNodeWithText("Couldn't request a reset link.", substring = true).performScrollTo()
        compose.capture("login-reset-failure-dark-large")
        compose.onNodeWithText("If that email has an account", substring = true).assertDoesNotExist()
        api.on("auth/request-reset", "{}", statusCode = 200)
        compose.onNodeWithText("Send reset link").performScrollTo().performClick()
        compose.awaitText("If that email has an account")
        compose.onNodeWithText("maya@example.com").assertExists()
        Assert.assertEquals(2, api.requests.count { it == "POST auth/request-reset" })
        Assert.assertEquals(1, api.requestBodies.filter { it.first == "POST" && it.second == "auth/request-reset" }.map { it.third }.distinct().size)
    }

    @Test fun rateLimitedLoginPreservesCredentialsAndLeavesResetAvailable() {
        // The app signs in with OPAQUE and never posts to the legacy auth/login: the wait is the
        // first sign-in request's answer (the fixture supplies the server-key check before it).
        api.onOpaqueSignIn("retained-password", "{}")
        api.onMethodResponse("auth/opaque/login/start", "POST") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(429)
                .setHeader("Content-Type", "application/json").setHeader("Retry-After", "120")
                .setBody("""{"detail":{"code":"auth_wait","retry_after":2}}""")
        }
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email").performTextInput("maya@example.com")
        compose.onNodeWithText("Password").performTextInput("retained-password")
        compose.onNodeWithText("Sign in", substring = false).performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Sign in", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Reset password", substring = false).assertIsEnabled()
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).assertIsEnabled()
        // The emailed code gets past the wait, so it is offered right there.
        compose.onNodeWithText(GET_SIGNIN_CODE).assertIsEnabled()
        compose.capture("login-wait-light")
        compose.onNodeWithText("maya@example.com").assertExists()
        Assert.assertEquals(1, api.requests.count { it == "POST auth/opaque/login/start" })
        // Install an expired fixture without another credential write. recordRetry alone
        // deliberately cannot shorten a live wait (AuthMessagesTest pins that rule).
        compose.runOnIdle {
            vm.authRetries.clear("password")
            vm.authRetries.recordRetry("password", AuthRetry(120, System.currentTimeMillis() / 1_000.0 - 5, false))
        }
        compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
        Assert.assertEquals(1, api.requests.count { it == "POST auth/opaque/login/start" })
    }

    @Test fun resetWaitBlocksOnlyResetAndKeepsTheDraft() {
        api.onMethodResponse("auth/request-reset", "POST") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(429).setHeader("Content-Type", "application/json")
                .setHeader("Retry-After", "120").setBody("{}")
        }
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email").performTextInput("maya@example.com")
        compose.onNodeWithText("Password").performTextInput("retained-password")
        compose.onNodeWithText("Forgot password?").performScrollTo().performClick()
        compose.capture("login-forgot-light")
        compose.onNodeWithText("Send reset link").performScrollTo().performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Send reset link").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Sign in", substring = false).assertIsEnabled()
        compose.onNodeWithText("maya@example.com").assertExists()
        Assert.assertEquals(1, api.requests.count { it == "POST auth/request-reset" })
    }
}
