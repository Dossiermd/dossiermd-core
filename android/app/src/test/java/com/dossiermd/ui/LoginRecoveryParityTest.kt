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
        // Where each control is LAID OUT, not the part of it the window shows: the form gained the
        // Secret Key and Create account rows, so on this 412x892 phone the reassurance now sits
        // below the fold, and `boundsInRoot` clips a node that is scrolled out of view to nothing.
        fun laidOut(text: String, substring: Boolean = false) =
            compose.onNodeWithText(text, substring = substring).fetchSemanticsNode().let {
                androidx.compose.ui.geometry.Rect(it.positionInRoot, androidx.compose.ui.unit.IntSize(it.size.width, it.size.height).toSize())
            }
        val email = laidOut("Email")
        val password = laidOut("Password")
        val signIn = laidOut("Sign in")
        val createAccount = laidOut("Create account")
        val recovery = laidOut("Sign in with your recovery phrase")
        val footer = laidOut("Your records are encrypted in storage.", substring = true)
        Assert.assertTrue(email.bottom <= password.top && password.bottom <= signIn.top)
        Assert.assertTrue(signIn.bottom <= createAccount.top && createAccount.bottom <= recovery.top)
        Assert.assertTrue(signIn.bottom <= recovery.top && recovery.bottom < footer.top)
        compose.capture("login-reference-layout-light")
        // The reassurance is still the last thing on the form, and scrolling reaches it.
        compose.onNodeWithText("Your records are encrypted in storage.", substring = true).performScrollTo().assertIsDisplayed()
    }
    @Test fun recoveryUsesSelectedRegionWithoutSubmittingCredentials() {
        var opened: String? = null
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm, onOpenRecovery = { opened = it }) }
        compose.onNodeWithText("Email").performTextInput("maya@example.com")
        compose.onNodeWithText("Password").performTextInput("retained-password")
        compose.onNodeWithText("Sign in with your recovery phrase").performScrollTo().performClick()
        compose.onNodeWithText("Continue in your browser", substring = true).assertExists()
        compose.captureDialog("login-recovery-handoff")
        compose.onNodeWithText("Continue in browser", substring = false).performClick()
        Assert.assertEquals(loginRecoveryUrl(vm.apiEnv), opened)
        compose.onNodeWithText("maya@example.com").assertExists()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
        // Each official server's recovery page is its own origin + /recover (the hosts live in Environments.kt).
        for (env in ApiEnv.REGIONS) {
            Assert.assertEquals("https://${java.net.URI(env.baseUrl).host}/recover", loginRecoveryUrl(env))
        }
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
        compose.onNodeWithText("Sign in with your recovery phrase").assertIsEnabled()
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
        compose.onNodeWithText("Send reset link").performScrollTo().performClick()
        compose.awaitText("Too many attempts. Try again in 2 minutes.")
        compose.onNodeWithText("Send reset link").assertIsNotEnabled()
        compose.onNodeWithText("Sign in", substring = false).assertIsEnabled()
        compose.onNodeWithText("maya@example.com").assertExists()
        Assert.assertEquals(1, api.requests.count { it == "POST auth/request-reset" })
    }
}
