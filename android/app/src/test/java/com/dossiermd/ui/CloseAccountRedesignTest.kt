package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonObject
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CloseAccountRedesignTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val path = "auth/close-account"
    private var dismissed = 0
    private var closed = 0
    private val keep = "Leave shared copies in place"
    private val revoke = "Revoke everything I shared"
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("auth/close-account/preview", """{"erase":[],"shared":[]}""").on("auth/2fa/status", """{"enabled":false}""")
        repo = api.repository()
    }
    @After fun teardown() {
        try { compose.clearSessionStore(repo.tokens) } finally { api.stop(); OfflineState.markOnline() }
    }
    private fun render(theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, contrast: Boolean = false,
                       width: Int = 412, height: Int = 900) {
        var open by mutableStateOf(true)
        compose.renderScreen(theme = theme, fontScale = scale, widthDp = width, heightDp = height) {
            DossierMDTheme(mode = theme, highContrast = contrast) {
                if (open) CloseAccountDialog(repo, { dismissed++; open = false }, { closed++ })
            }
        }
        compose.awaitText(keep)
        compose.waitUntil(5000) { compose.onAllNodesWithText("Checking two-factor authentication…").fetchSemanticsNodes().isEmpty() }
    }
    private fun select(text: String) {
        compose.awaitText(text)
        compose.onNodeWithText(text).performScrollTo().performClick()
    }
    // The final step is the shared ConfirmDialog's type-to-confirm gate: typing the word
    // is what turns "Close account" from disabled to a real submit.
    private fun typeConfirm(password: String = "test-password", code: String? = null) {
        compose.onNodeWithText("Your password").performTextReplacement(password)
        if (code != null) compose.onNodeWithText("Authentication code").performTextReplacement(code)
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("CLOSE")
    }
    private fun awaitConfirmEnabled() {
        compose.waitUntil(5000) {
            compose.onAllNodes(hasText("Close account", substring = false) and isEnabled()).fetchSemanticsNodes().size == 1
        }
    }
    private fun assertEmptyField(label: String) {
        compose.onNodeWithText(label).assert(SemanticsMatcher.expectValue(
            androidx.compose.ui.semantics.SemanticsProperties.EditableText, androidx.compose.ui.text.AnnotatedString("")))
    }
    private fun tapConfirm() { compose.onNodeWithText("Close account", substring = false).performClick() }
    private fun success(mode: String, delay: Long = 0) {
        api.on(path, """{"closed":true,"shared_data":"$mode","shares_revoked":2}""", bodyDelayMs = delay)
    }
    private fun payloads() = api.requestBodies.filter { it.first == "POST" && it.second == path }

    @Test fun choosingAModeDoesNotPostUntilTypedAndConfirmed() {
        success("keep"); render(); select(keep)
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        Assert.assertTrue(payloads().isEmpty())
        typeConfirm()
        compose.onNodeWithText("Close account", substring = false).assertIsEnabled()
    }
    @Test fun keepPostsExactChoiceAndClosesOnce() {
        success("keep", 700); render(); select(keep)
        typeConfirm(); tapConfirm()
        compose.onNodeWithText("Close account…", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        Assert.assertEquals(0, dismissed)
        compose.waitUntil(5000) { closed == 1 }
        Assert.assertEquals(1, dismissed)
        Assert.assertEquals(1, payloads().size)
        val body = Gson().fromJson(payloads().single().third, JsonObject::class.java)
        Assert.assertTrue(body["confirm"].asBoolean)
        Assert.assertEquals("keep", body["shared_data"].asString)
    }
    @Test fun revokePostsExactChoice() {
        success("revoke"); render(); select(revoke)
        typeConfirm(); tapConfirm()
        compose.waitUntil(5000) { closed == 1 }
        Assert.assertEquals("revoke", Gson().fromJson(payloads().single().third, JsonObject::class.java)["shared_data"].asString)
    }
    @Test fun acceptedClosureSignsOutAndShowsCompletionCopyOnLoginScreen() {
        api.on(path, """{"closed":true,"shared_data":"keep","shares_revoked":0,"families_erased":1,"request_id":"close-1"}""", statusCode = 202)
        api.on("auth/logout", "", statusCode = 204)
        // Reproduce a preceding refusal test's stored tokens even when this method runs alone.
        runBlocking { repo.tokens.save(TokenPair("previous-access", "previous-refresh")) }
        val vm = compose.loggedInTestViewModel(repo)
        Assert.assertTrue(vm.auth is AuthState.LoggedIn)
        Assert.assertTrue("Synthetic session setup must not restore inherited credentials", api.requests.isEmpty())
        runBlocking {
            Assert.assertTrue(repo.tokens.hasSession())
            Assert.assertTrue(repo.tokens.accessToken() == "access")
            Assert.assertTrue(repo.tokens.refreshToken() == "refresh")
        }
        compose.renderScreen {
            if (vm.auth == AuthState.LoggedOut) {
                LoginScreen(vm)
            } else {
                CloseAccountDialog(repo, {}, { vm.logout(message = ErasureCopy.CLOSED) })
            }
        }
        select(keep); typeConfirm(); tapConfirm()
        compose.awaitText("Your account is closed. Deletion finishes within minutes.")
        Assert.assertEquals(AuthState.LoggedOut, vm.auth)
        runBlocking {
            Assert.assertFalse(repo.tokens.hasSession())
            Assert.assertNull(repo.tokens.refreshToken())
        }
        Assert.assertEquals(1, payloads().size)
        Assert.assertFalse(api.requests.any { it.startsWith("GET erasure-requests/") })
    }
    @Test fun failedClosureRetainsChoiceAndRetriesSamePayload() {
        api.on(path, "{}", statusCode = 503); render(); select(keep)
        typeConfirm(); tapConfirm()
        compose.awaitText("We couldn't confirm whether your account closed.")
        compose.onNodeWithText("Cancel").assertIsEnabled()
        Assert.assertEquals(0, closed); Assert.assertEquals(0, dismissed)
        compose.onNodeWithText("Close account", substring = false).assertIsEnabled()
        compose.onNodeWithText("Your password").assertIsNotEnabled()
        compose.onNodeWithTag("confirm-type-to-confirm").assertTextContains("CLOSE")
        val original = Gson().fromJson(payloads().single().third, JsonObject::class.java)
        Assert.assertEquals("keep", original["shared_data"].asString)
        Assert.assertEquals("test-password", original["password"].asString)
        compose.captureDialog("close-account-error")
        success("keep")
        // The typed word survives the failed attempt, so retrying is one more tap on the same button.
        tapConfirm()
        compose.waitUntil(5000) { closed == 1 }
        Assert.assertEquals(2, payloads().size)
        Assert.assertEquals(payloads()[0].third, payloads()[1].third)
    }
    @Test fun applianceHtmlRefusalRetainsTheExactSubmittedChoice() {
        api.on(path, "<html>Sign in to Wi-Fi</html>", statusCode = 403, contentType = "text/html")
        render(); select(keep); typeConfirm(); tapConfirm()
        compose.awaitText("We couldn't confirm whether your account closed.")
        Assert.assertEquals(0, closed)
        success("keep"); tapConfirm()
        compose.waitUntil(5000) { closed == 1 }
        Assert.assertEquals(payloads()[0].third, payloads()[1].third)
    }
    @Test fun falseClosureReceiptDoesNotSignOut() {
        api.on(path, """{"closed":false,"shared_data":"revoke","shares_revoked":0}""")
        render(); select(revoke)
        typeConfirm(); tapConfirm()
        compose.awaitText("We couldn't confirm whether your account closed.")
        Assert.assertEquals(0, closed); Assert.assertEquals(0, dismissed)
        compose.onNodeWithText("Cancel").performClick()
        Assert.assertEquals(1, dismissed)
    }
    @Test fun lightClosureExplainsSoleFamiliesWillBeDeleted() {
        render()
        compose.onNodeWithText("Families only you can sign into will be deleted.", substring = true).assertExists()
        compose.onNodeWithText("Delete everything").assertDoesNotExist()
        compose.captureDialog("close-account-light")
    }
    @Test fun darkClosure() { render(ThemeMode.DARK); compose.captureDialog("close-account-dark") }
    @Test fun highContrastClosure() { render(contrast = true); compose.captureDialog("close-account-high-contrast") }
    @Test fun enlargedClosureKeepsBothChoicesReachable() {
        render(ThemeMode.DARK, 2f)
        compose.captureDialog("close-account-large")
        compose.onNodeWithText("Your password").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(revoke).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Cancel").assertIsDisplayed()
        compose.captureDialog("close-account-large-choices")
        compose.onNodeWithText(keep).performScrollTo().assertIsDisplayed()
    }
    @Test fun landscapeClosureCanReachLastChoiceAndCancel() {
        render(scale = 2f, contrast = true, width = 900, height = 412)
        compose.onNodeWithText(revoke).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Cancel").assertIsDisplayed()
        compose.captureDialog("close-account-landscape-large")
    }

    // Every closure starts with credentials. Known 400 refusals discard those credentials,
    // refresh factor status and keep the mode/typed confirmation available for a corrected retry.

    @Test fun passwordRequiredRefusalClearsCredentialsAndRetriesWithReplacement() {
        api.on(path, """{"detail":"password_required"}""", statusCode = 400)
        render(); select(keep)
        typeConfirm(); awaitConfirmEnabled(); tapConfirm()
        // This copy is already above the field; a second instance proves the refusal arrived.
        compose.waitUntil(5000) {
            compose.onAllNodesWithText("Enter your password to close your account, even when your family keeps its data.").fetchSemanticsNodes().size == 2
        }
        Assert.assertEquals(0, closed); Assert.assertEquals(0, dismissed)
        Assert.assertEquals(1, payloads().size)
        assertEmptyField("Your password")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        compose.onNodeWithTag("confirm-type-to-confirm").assertTextContains("CLOSE")
        compose.onNodeWithText("Your password").performTextReplacement("hunter2")
        success("keep")
        awaitConfirmEnabled(); tapConfirm()
        compose.waitUntil(5000) { closed == 1 }
        Assert.assertEquals(2, payloads().size)
        val expected = Gson().fromJson(payloads().first().third, JsonObject::class.java)
        Assert.assertEquals("test-password", expected["password"].asString)
        Assert.assertEquals("keep", expected["shared_data"].asString)
        expected.addProperty("password", "hunter2")
        Assert.assertEquals(expected, Gson().fromJson(payloads().last().third, JsonObject::class.java))
    }

    @Test fun wrongPassword400IsRetryableWithRequiredCredentials() {
        api.on(path, """{"detail":"current password is incorrect"}""", statusCode = 400)
        render(); select(revoke); typeConfirm(password = "wrong"); awaitConfirmEnabled(); tapConfirm()
        compose.awaitText("That password didn't match.")
        Assert.assertEquals(0, closed); Assert.assertEquals(0, dismissed)
        Assert.assertEquals(1, payloads().size)
        assertEmptyField("Your password")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        compose.onNodeWithTag("confirm-type-to-confirm").assertTextContains("CLOSE")
        compose.onNodeWithText("Your password").performTextReplacement("correct-password")
        success("revoke"); awaitConfirmEnabled(); tapConfirm()
        compose.waitUntil(5000) { closed == 1 }
        Assert.assertEquals(2, payloads().size)
        val expected = Gson().fromJson(payloads().first().third, JsonObject::class.java)
        Assert.assertEquals("wrong", expected["password"].asString)
        Assert.assertEquals("revoke", expected["shared_data"].asString)
        expected.addProperty("password", "correct-password")
        Assert.assertEquals(expected, Gson().fromJson(payloads().last().third, JsonObject::class.java))
    }

    @Test fun aPasskeyOnlyAccountIsAskedForItsPasskeyAndKeepsThePassword() {
        // Security review: close-account needs the passkey on a passkey-only account. The refusal
        // keeps what was typed so the next Close adds the passkey to the same password.
        api.on(path, """{"detail":{"code":"passkey_required","message":"Server copy is not trusted"}}""", statusCode = 400)
        render(); select(revoke); typeConfirm(password = "pw-typed"); awaitConfirmEnabled(); tapConfirm()
        compose.awaitText(PASSKEY_REQUIRED)
        Assert.assertEquals(0, closed)
        compose.onNodeWithText("Your password").assert(SemanticsMatcher.expectValue(
            androidx.compose.ui.semantics.SemanticsProperties.InputText, androidx.compose.ui.text.AnnotatedString("pw-typed")))
        val sent = Gson().fromJson(payloads().single().third, JsonObject::class.java)
        Assert.assertFalse("no passkey until the server asks", sent.has("passkey_handle"))
    }

    @Test fun invalidFactor400IsRetryableWithRequiredCredentials() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        api.on(path, """{"detail":"invalid two-factor code"}""", statusCode = 400)
        render(); select(keep)
        compose.awaitText("Authentication code")
        typeConfirm(code = "wrong-code"); awaitConfirmEnabled(); tapConfirm()
        compose.awaitText("Invalid code. Try again.")
        Assert.assertEquals(0, closed); Assert.assertEquals(0, dismissed)
        Assert.assertEquals(1, payloads().size)
        compose.awaitText("Authentication code")
        assertEmptyField("Your password"); assertEmptyField("Authentication code")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        compose.onNodeWithTag("confirm-type-to-confirm").assertTextContains("CLOSE")
        compose.onNodeWithText("Your password").performTextReplacement("test-password")
        compose.onNodeWithText("Authentication code").performTextReplacement("unused-recovery-code")
        success("keep"); awaitConfirmEnabled(); tapConfirm()
        compose.waitUntil(5000) { closed == 1 }
        Assert.assertEquals(2, payloads().size)
        val expected = Gson().fromJson(payloads().first().third, JsonObject::class.java)
        Assert.assertEquals("keep", expected["shared_data"].asString)
        Assert.assertEquals("test-password", expected["password"].asString)
        Assert.assertEquals("wrong-code", expected["totp_code"].asString)
        expected.addProperty("totp_code", "unused-recovery-code")
        Assert.assertEquals(expected, Gson().fromJson(payloads().last().third, JsonObject::class.java))
    }

    @Test fun sharedEverythingClosureRequiresPasswordBeforeAnyPost() {
        render(); select(keep)
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("CLOSE")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        Assert.assertTrue(payloads().isEmpty())
        compose.onNodeWithText("Your password").performTextInput("hunter2")
        compose.onNodeWithText("Close account", substring = false).assertIsEnabled()
    }

    @Test fun failedFactorStatusKeepsClosureDisabledAndCanRetry() {
        api.on("auth/2fa/status", "{}", statusCode = 503)
        render(); select(keep); typeConfirm()
        compose.awaitText("Couldn't check two-factor authentication. Try again.")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        Assert.assertTrue(payloads().isEmpty())
        api.on("auth/2fa/status", """{"enabled":false}""")
        compose.onNodeWithText("Try again").performClick()
        compose.waitUntil(5000) { compose.onAllNodesWithText("Couldn't check two-factor authentication. Try again.").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Close account", substring = false).assertIsEnabled()
    }

    @Test fun pendingRecoveryFactorReadCannotReuseItsPriorOffStatus() {
        render(); select(keep); typeConfirm()
        awaitConfirmEnabled()
        val arrived = CountDownLatch(1)
        val release = CountDownLatch(1)
        api.onMethodResponse("auth/2fa/status", "GET") {
            arrived.countDown()
            release.await(10, TimeUnit.SECONDS)
            MockResponse().setHeader("Content-Type", "application/json").setBody("""{"enabled":true}""")
        }
        val previousNowMs = OfflineState.nowMs
        val clockOrigin = System.currentTimeMillis() - compose.mainClock.currentTime
        val recoveryVersion = OfflineState.recoveryVersion
        try {
            // The dwell uses a wall clock; tie its test seam to the frames we advance here.
            OfflineState.nowMs = { clockOrigin + compose.mainClock.currentTime }
            compose.runOnIdle {
                OfflineState.markOffline(null)
                Assert.assertFalse(OfflineState.markReachable())
                Assert.assertTrue(OfflineState.offline)
                Assert.assertEquals(recoveryVersion, OfflineState.recoveryVersion)
            }
            // Settle the offline frame before driving a genuine automatic recovery through the dwell.
            compose.waitForIdle()
            compose.mainClock.advanceTimeBy(OfflineState.MIN_DWELL_MS)
            compose.waitForIdle()
            compose.runOnIdle {
                Assert.assertTrue(OfflineState.markReachable())
                Assert.assertFalse(OfflineState.offline)
                Assert.assertEquals(recoveryVersion + 1, OfflineState.recoveryVersion)
            }
            // A raw latch predicate doesn't synchronize the recomposition that starts the GET.
            compose.waitForIdle()
            compose.waitUntil(5000) { arrived.count == 0L }
            compose.awaitText("Checking two-factor authentication…")
            compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
            tapConfirm()
            Assert.assertTrue(payloads().isEmpty())
        } finally {
            release.countDown()
            OfflineState.nowMs = previousNowMs
        }
        compose.awaitText("Authentication code")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        Assert.assertTrue(payloads().isEmpty())
        compose.onNodeWithText("Authentication code").performTextReplacement("unused-recovery-code")
        success("keep"); awaitConfirmEnabled(); tapConfirm()
        compose.waitUntil(5000) { closed == 1 }
        val body = Gson().fromJson(payloads().single().third, JsonObject::class.java)
        Assert.assertEquals("keep", body["shared_data"].asString)
        Assert.assertEquals("test-password", body["password"].asString)
        Assert.assertEquals("unused-recovery-code", body["totp_code"].asString)
    }

    @Test fun changedFactorEnrollmentRefreshesAfterARefusal() {
        api.on(path, """{"detail":"invalid two-factor code"}""", statusCode = 400)
        render(); select(keep); typeConfirm()
        api.on("auth/2fa/status", """{"enabled":true}""")
        tapConfirm()
        compose.awaitText("Authentication code")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        Assert.assertEquals(1, payloads().size)
    }

    @Test fun factorMustBeEnteredBeforeClosure() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        render(); select(keep); typeConfirm()
        compose.awaitText("Authentication code")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        Assert.assertTrue(payloads().isEmpty())
        compose.onNodeWithText("Authentication code").performTextInput("unused-recovery-code")
        compose.onNodeWithText("Close account", substring = false).assertIsEnabled()
    }
    private fun reauthRefusalKeepsSession(detail: String, message: String) {
        api.on(path, """{"detail":"$detail"}""", statusCode = 400)
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        render(); select(keep); typeConfirm(); awaitConfirmEnabled(); tapConfirm()
        compose.awaitText(message)
        Assert.assertEquals(0, closed)
        Assert.assertEquals(0, dismissed)
        runBlocking { Assert.assertTrue(repo.tokens.hasSession()) }
        Assert.assertEquals(1, payloads().size)
    }

    @Test fun wrongPassword400KeepsSessionAndCloseDialog() =
        reauthRefusalKeepsSession("current password is incorrect", "That password didn't match.")

    @Test fun missingFactor400KeepsSessionAndCloseDialog() =
        reauthRefusalKeepsSession("two-factor code is required", "Enter the 6-digit code from your app or a recovery code.")

    @Test fun invalidFactor400KeepsSessionAndCloseDialog() =
        reauthRefusalKeepsSession("invalid two-factor code", "Invalid code. Try again.")

    @Test fun confirmStaysDisabledUntilPasswordEnteredOncePasswordIsRequired() {
        render(); select(keep)
        typeConfirm(password = "")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
        Assert.assertTrue(payloads().isEmpty())
        compose.onNodeWithText("Your password").performTextReplacement("correct-password")
        awaitConfirmEnabled()
    }

}
