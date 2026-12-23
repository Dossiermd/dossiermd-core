package com.dossiermd.ui

import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LocalRippleConfiguration
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.robolectric.shadows.ShadowDialog
import org.robolectric.shadows.ShadowLooper
import org.robolectric.RuntimeEnvironment
import androidx.compose.ui.text.AnnotatedString
import com.dossiermd.data.ApiService
import com.dossiermd.data.ApiTokenCreate
import com.dossiermd.data.ApiTokenOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.OfflinePolicy
import com.google.gson.JsonParser
import kotlinx.coroutines.awaitCancellation
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.assertFalse
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.atomic.AtomicInteger

/** PAT step-up twin of web DeveloperPage.test.tsx / iOS ApiKeysCreateTests.swift. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ApiKeysCreateTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var vm: MainViewModel? = null
    private lateinit var originalQualifiers: String
    private var originalFontScale = 1f

    @Before fun setup() {
        originalQualifiers = RuntimeEnvironment.getQualifiers()
        originalFontScale = RuntimeEnvironment.getApplication().resources.configuration.fontScale
        api = FakeApi().strict()
            .on(PATH, "[]")
            .on("$PATH/scopes", "[]")
            .on("auth/2fa/status", """{"enabled":false}""")
            .onMethod(PATH, "POST", MINTED, statusCode = 201)
            .onMethod("auth/logout", "POST", "", statusCode = 204)
    }

    @After fun teardown() {
        try { api.assertNoUnmatchedRequests() } finally {
            vm?.onAppBackgrounded()
            api.stop()
            RuntimeEnvironment.setQualifiers(originalQualifiers)
            RuntimeEnvironment.setFontScale(originalFontScale)
        }
    }

    private fun open(enabled: Boolean = false, role: String = "owner", repo: DossierMDRepository = api.repository()) {
        api.on("auth/2fa/status", """{"enabled":$enabled}""")
        compose.renderScreen(heightDp = 900) { StandaloneApiKeysScreen(repo, testSession(role = role).copy(featureFlags = mapOf("public_api" to true))) }
        compose.awaitText("You have no API keys.")
        // Opening the form performs reads only; creation needs an explicit password-confirmed tap.
        compose.onNodeWithText("Create API key", substring = false).performClick()
        compose.awaitText("Current password")
        compose.waitUntil(5_000) { api.requests.contains("GET auth/2fa/status") }
        if (enabled) compose.awaitText(FACTOR)
        assertEquals(0, posts())
    }

    @Test fun managementRemainsReachableFromSettingsWhenPolicyIsOff() {
        api.on("families/$FAMILY_ID/usage", "{}")
            .on("auth/account-policy", """{"signup_enabled":false}""")
        val repo = api.repository()
        val session = testSession().copy(featureFlags = mapOf("public_api" to false))
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        val opened = androidx.compose.runtime.mutableStateOf(false)
        compose.renderScreen(heightDp = 900) {
            if (opened.value) StandaloneApiKeysScreen(repo, session)
            else SettingsScreen(model, session, onOpenApiKeys = { opened.value = true })
        }
        compose.onNodeWithText("Advanced", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("API keys", substring = false).performScrollTo().performClick()
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key", substring = false).assertDoesNotExist()
        assertEquals(0, posts())
    }

    @Test fun switchingToDeniedFamilyClosesCreationWithoutMinting() {
        val repo = api.repository()
        val selected = androidx.compose.runtime.mutableStateOf(testSession().copy(featureFlags = mapOf("public_api" to true)))
        compose.renderScreen(heightDp = 900) { StandaloneApiKeysScreen(repo, selected.value) }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key", substring = false).performClick()
        compose.awaitText("Current password")
        compose.runOnIdle { selected.value = selected.value.copy(activeFamilyId = "B", featureFlags = mapOf("public_api" to false)) }
        compose.onNodeWithText("Current password", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Create API key", substring = false).assertDoesNotExist()
        assertEquals(0, posts())
    }

    private fun fill(password: String = "current-password", code: String? = null) {
        compose.onNodeWithText("Name", substring = false).performTextInput("Home dashboard")
        compose.onNodeWithText("Current password", substring = false).performScrollTo().performTextInput(password)
        code?.let { compose.onNodeWithText(FACTOR, substring = false).performScrollTo().performTextInput(it) }
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("Create key", substring = false) and isEnabled()).fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithText("Create key", substring = false).assertIsEnabled()
    }

    private fun submit() = compose.onNodeWithText("Create key", substring = false).performClick()
    private fun posts() = api.requests.count { it == "POST $PATH" }
    private fun assertCredentialsCleared(withCode: Boolean) {
        compose.onNodeWithText("Current password", substring = false).assert(
            SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString("")),
        )
        if (withCode) compose.onNodeWithText(FACTOR, substring = false).assert(
            SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString("")),
        )
        compose.onNodeWithText("Create key", substring = false).assertIsNotEnabled()
    }

    @Test fun sendsUnchangedPasswordTrimmedRecoveryCodeAndNoIdempotencyKeyThenClearsAfterSuccess() {
        open(enabled = true)
        fill(" current-password ", "  abcd-1234  ")
        submit()
        compose.awaitText("dmk_shown_once_1234")
        val sent = JsonParser.parseString(api.requestBodies.first { it.first == "POST" && it.second == PATH }.third).asJsonObject
        assertEquals(" current-password ", sent["current_password"].asString)
        assertEquals("abcd-1234", sent["totp_code"].asString)
        assertEquals("read", sent["scopes"].asJsonArray.single().asString)
        assertEquals("90d", sent["expires_in"].asString)
        assertEquals(testSession().activeFamilyId, sent["family_id"].asString)
        assertEquals(true, sent["read_only"].asBoolean)
        assertEquals(1, posts())
        assertFalse(api.requestIdempotencyKeys.any { it.first == PATH })
        compose.onNodeWithText("Done — I've saved it", substring = false).performClick()
        compose.onNodeWithText("Create API key", substring = false).performClick()
        compose.awaitText(FACTOR)
        assertCredentialsCleared(withCode = true)
        compose.onNodeWithText("dmk_shown_once_1234", substring = false).assertDoesNotExist()
    }

    @Test fun twoFactorOffOmitsCodeAndViewerCanCreateADownscopedKey() {
        open(role = "viewer")
        fill()
        compose.onNodeWithText(FACTOR).assertDoesNotExist()
        submit()
        compose.awaitText("dmk_shown_once_1234")
        val sent = JsonParser.parseString(api.requestBodies.first { it.first == "POST" }.third).asJsonObject
        assertEquals("current-password", sent["current_password"].asString)
        assertFalse(sent.has("totp_code"))
    }

    @Test fun neverExpiryIsSentAsExplicitJsonNull() {
        open()
        fill()
        compose.onNodeWithText("Advanced options", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Never", substring = false).performScrollTo().performClick()
        submit()
        compose.awaitText("dmk_shown_once_1234")
        val sent = JsonParser.parseString(api.requestBodies.first { it.first == "POST" }.third).asJsonObject
        assertTrue(sent.has("expires_in"))
        assertTrue(sent["expires_in"].isJsonNull)
        assertFalse(sent.has("totp_code"))
    }

    private fun refused(status: Int, detail: String, expected: String) {
        api.onMethod(PATH, "POST", """{"detail":"$detail"}""", statusCode = status)
        open(enabled = true)
        fill(code = "123456")
        submit()
        compose.awaitText(expected)
        assertCredentialsCleared(withCode = true)
        assertEquals(1, posts())
    }

    @Test fun wrongPasswordUsesStepUpCopyAndClearsCredentials() =
        refused(400, "current password is incorrect", "That password didn't match.")

    @Test fun requiredCodeUsesStepUpCopyAndClearsCredentials() =
        refused(400, "two-factor code is required", "Enter the 6-digit code from your app or a recovery code.")

    @Test fun invalidCodeUsesStepUpCopyAndClearsCredentials() =
        refused(400, "invalid two-factor code", "Invalid code. Try again.")

    @Test fun throttledStepUpRetainsCredentialsAndWaitsBeforeRetry() {
        api.onMethod(PATH, "POST", "{}", statusCode = 429)
        api.on("auth/2fa/status", """{"enabled":true}""")
        val repo = api.repository()
        val credentials = ApiKeyCreateCredentials()
        val now = androidx.compose.runtime.mutableStateOf(1_000.0)
        compose.renderScreen(heightDp = 900) {
            val scope = androidx.compose.runtime.rememberCoroutineScope()
            val writes = androidx.compose.runtime.remember { ApiKeyCreateWrites(scope, retryClock = { now.value }).also { it.open() } }
            CreateApiKeyDialog(repo, FAMILY_ID, writes, { false }, credentials = credentials)
        }
        compose.awaitText("Current password")
        compose.awaitText(FACTOR)
        fill(code = "123456")
        submit()
        compose.awaitText("Too many attempts. Try again in 1 minute.")
        assertEquals("current-password", credentials.password)
        assertEquals("123456", credentials.code)
        compose.onNodeWithText("Create key", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled()
        assertEquals(1, posts())
        compose.runOnIdle { now.value = 1_059.0 }
        compose.onNodeWithText("Create key", substring = false).assertIsNotEnabled()
        assertEquals(1, posts())
        api.onMethod(PATH, "POST", MINTED, statusCode = 201)
        compose.runOnIdle { now.value = 1_060.0 }
        compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
        assertEquals(1, posts())
        assertEquals("current-password", credentials.password)
        assertEquals("123456", credentials.code)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("dmk_shown_once_1234")
        assertEquals(2, posts())
    }

    @Test fun ordinaryRefusalAfterAnExpiredCreateWaitStillShowsItsExplanation() {
        api.onMethod(PATH, "POST", "{}", statusCode = 429)
        val repo = api.repository()
        val now = androidx.compose.runtime.mutableStateOf(1_000.0)
        compose.renderScreen(heightDp = 900) {
            val scope = androidx.compose.runtime.rememberCoroutineScope()
            val writes = androidx.compose.runtime.remember { ApiKeyCreateWrites(scope, retryClock = { now.value }).also { it.open() } }
            CreateApiKeyDialog(repo, FAMILY_ID, writes, { false })
        }
        compose.awaitText("Current password")
        fill()
        submit()
        compose.awaitText("Too many attempts. Try again in 1 minute.")
        // Expire the original deadline; recording an earlier one deliberately cannot shorten it.
        compose.runOnIdle { now.value = 1_060.0 }
        assertEquals(1, posts())
        api.onMethod(PATH, "POST", """{"detail":"current password is incorrect"}""", statusCode = 400)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("That password didn't match.")
        compose.onNodeWithText("Home dashboard").assertExists()
        assertEquals(2, posts())
    }

    @Test fun emptyCreateDetailUsesFallbackAndClearsCredentials() =
        refused(400, "", "Could not create the API key.")

    @Test fun whitespaceCreateDetailUsesFallbackAndClearsCredentials() =
        refused(400, "   ", "Could not create the API key.")

    @Test fun validationStringUsesSharedCreateCopyAndClearsCredentials() =
        refused(422, "Field required", "Check the name and options, then try again.")

    @Test fun validationArrayUsesSharedCreateCopyAndClearsCredentials() {
        api.onMethod(PATH, "POST", """{"detail":[{"loc":["body","name"],"msg":"Field required","type":"missing"}]}""", statusCode = 422)
        open(enabled = true)
        fill(code = "123456")
        submit()
        compose.awaitText("Check the name and options, then try again.")
        assertCredentialsCleared(withCode = true)
        assertEquals(1, posts())
    }

    @Test fun missingFamilyRefusalKeepsServerCopyAndClearsCredentials() =
        refused(404, "family not found", "family not found")

    @Test fun nonDossierMD422UsesTheSharedCreateFallback() {
        api.on(PATH, "[]", contentType = "text/html")
            .onMethod(PATH, "POST", "<html>Proxy refusal</html>", statusCode = 422)
        open(enabled = true)
        fill(code = "123456")
        submit()
        compose.awaitText("Could not create the API key.")
        assertCredentialsCleared(withCode = true)
        assertEquals(1, posts())
    }

    @Test fun nonDossierMD400WithJsonLookingDetailUsesTheSharedCreateFallback() {
        api.on(PATH, "[]", contentType = "text/html")
            .onMethod(PATH, "POST", """{"detail":"invalid two-factor code"}""", statusCode = 400)
        open()
        fill()
        submit()
        compose.awaitText("Could not create the API key.")
        assertCredentialsCleared(withCode = false)
        compose.onNodeWithText(FACTOR).assertDoesNotExist()
        assertEquals(1, api.requests.count { it == "GET auth/2fa/status" })
        assertEquals(1, posts())
    }

    @Test fun staleOffStatusRevealsRequiredFactorAfterRefusal() {
        api.onMethod(PATH, "POST", """{"detail":"two-factor code is required"}""", statusCode = 400)
        open()
        fill()
        submit()
        compose.awaitText(FACTOR)
        compose.awaitText("Enter the 6-digit code from your app or a recovery code.")
        assertCredentialsCleared(withCode = true)
    }

    @Test fun lostCreateAnswerUsesUnknownCopyRefreshesListAndNeverReplays() {
        api.onMethod(PATH, "POST", "{}", statusCode = 503)
        open()
        fill()
        submit()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        assertCredentialsCleared(withCode = false)
        assertEquals(1, posts())
        compose.waitUntil(5_000) { api.requests.count { it == "GET $PATH" } == 2 }
    }

    @Test fun html502UsesUnknownCopyRefreshesListAndNeverReplays() {
        api.on(PATH, "[]", contentType = "text/html")
            .onMethod(PATH, "POST", "<html>Proxy unavailable</html>", statusCode = 502)
        open()
        fill()
        submit()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        assertCredentialsCleared(withCode = false)
        assertEquals(1, posts())
        compose.waitUntil(5_000) { api.requests.count { it == "GET $PATH" } == 2 }
    }

    @Test fun transportTimeoutAfterDispatchUsesUnknownCopyAndNeverReplays() {
        val repo = api.repository()
        val raw = repo.rawApi
        val creates = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun createApiToken(body: ApiTokenCreate): ApiTokenOut {
                creates.incrementAndGet()
                throw java.net.SocketTimeoutException("Synthetic dispatched timeout")
            }
        })
        open(repo = repo)
        fill()
        submit()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        assertCredentialsCleared(withCode = false)
        assertEquals(1, creates.get())
    }

    @Test fun statusFailureBlocksCreationAndCanBeRetried() {
        val repo = api.repository()
        api.on("auth/2fa/status", "{}", statusCode = 503)
        compose.renderScreen { StandaloneApiKeysScreen(repo, testSession().copy(featureFlags = mapOf("public_api" to true))) }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key", substring = false).performClick()
        compose.awaitText("Two-factor status couldn't be checked. Connect to the internet and try again.")
        compose.onNodeWithText("Create key", substring = false).assertIsNotEnabled()
        assertEquals(0, posts())
        api.on("auth/2fa/status", """{"enabled":true}""")
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText(FACTOR)
    }

    @Test fun unansweredCreateClearsCredentialsAndReleasesTheBusyGuardAtTheFormDeadline() {
        val creates = AtomicInteger()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun createApiToken(body: ApiTokenCreate): ApiTokenOut {
                creates.incrementAndGet()
                awaitCancellation()
            }
        })
        open(enabled = true, repo = repo)
        fill(code = "123456")
        submit()
        compose.waitUntil(5_000) { creates.get() == 1 }
        compose.onNodeWithText("Create key", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2_000)
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        compose.advanceVirtualTime(4_000)
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        assertCredentialsCleared(withCode = true)
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled()
        assertEquals(1, creates.get())
    }

    @Test fun successClearsTheOriginalCredentialsBeforeDone() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        val repo = api.repository()
        val credentials = ApiKeyCreateCredentials()
        val model = compose.loggedInTestViewModel(repo, testSession().copy(featureFlags = mapOf("public_api" to true))).also { vm = it }
        val writes = model.apiKeyCreateWrites(testSession().copy(featureFlags = mapOf("public_api" to true)))
        writes.open()
        compose.renderScreen(heightDp = 900) {
            CreateApiKeyDialog(repo, FAMILY_ID, writes, { false }, credentials = credentials)
        }
        compose.awaitText("Current password")
        compose.awaitText(FACTOR)
        fill(code = "123456")
        submit()
        compose.awaitText("dmk_shown_once_1234")
        assertEquals("", credentials.password)
        assertEquals("", credentials.code)
        assertEquals("dmk_shown_once_1234", writes.token)
        compose.onNodeWithText("Done — I've saved it").assertExists()
    }

    @Test fun viewModelRevealSurvivesRecreationAndOnlyDoneDismisses() {
        val session = testSession().copy(featureFlags = mapOf("public_api" to true))
        val repo = api.repository()
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        RuntimeEnvironment.setQualifiers("+w412dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val restoration = StateRestorationTester(compose)
        restoration.setContent { DossierMDTheme { ApiKeysScreen(repo, session, createWrites = model.apiKeyCreateWrites(session)) } }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key").performClick()
        compose.awaitText("Current password")
        fill()
        submit()
        compose.awaitText("dmk_shown_once_1234")
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText("dmk_shown_once_1234")
        val dialog = requireNotNull(ShadowDialog.getLatestDialog())
        compose.runOnIdle {
            dialog.onBackPressed()
            val event = android.view.MotionEvent.obtain(0, 0, android.view.MotionEvent.ACTION_DOWN, -20f, -20f, 0)
            dialog.onTouchEvent(event)
            event.recycle()
        }
        compose.onNodeWithText("dmk_shown_once_1234").assertExists()
        compose.onNodeWithText("Done — I've saved it").performClick()
        compose.onNodeWithText("dmk_shown_once_1234").assertDoesNotExist()
        assertEquals(null, model.apiKeyCreateWrites(session).token)
        assertEquals(1, posts())
    }

    @Test fun inFlightCreateSurvivesRecreationAndReportsItsUnknownOutcome() {
        val session = testSession().copy(featureFlags = mapOf("public_api" to true))
        val repo = api.repository()
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        val creates = AtomicInteger()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun createApiToken(body: ApiTokenCreate): ApiTokenOut {
                creates.incrementAndGet()
                kotlinx.coroutines.delay(3_000)
                throw java.io.IOException("Connection lost")
            }
        })
        RuntimeEnvironment.setQualifiers("+w412dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val restoration = StateRestorationTester(compose)
        restoration.setContent { DossierMDTheme { ApiKeysScreen(repo, session, createWrites = model.apiKeyCreateWrites(session)) } }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key").performClick()
        compose.awaitText("Current password")
        fill()
        submit()
        compose.waitUntil { creates.get() == 1 }
        restoration.emulateSavedInstanceStateRestore()
        compose.advanceVirtualTime(4_000)
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        assertCredentialsCleared(withCode = false)
        assertEquals(1, creates.get())
        compose.waitUntil { api.requests.count { it == "GET $PATH" } >= 2 }
    }

    private fun recreateDuringCreate(ownerProof: Boolean, fails: Boolean) {
        val session = testSession()
        val repo = api.repository()
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        val release = kotlinx.coroutines.CompletableDeferred<Unit>()
        val creates = AtomicInteger()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun createApiToken(body: ApiTokenCreate): ApiTokenOut {
                creates.incrementAndGet()
                if (ownerProof) {
                    assertEquals("owner-grant", body.attempt_grant)
                    assertEquals(43, body.preauth_nonce!!.length)
                } else {
                    assertEquals(null, body.attempt_grant)
                    assertEquals(null, body.preauth_nonce)
                }
                release.await()
                if (fails) throw java.io.IOException("Connection lost after dispatch")
                return raw.createApiToken(body)
            }
        })
        api.on("me", com.google.gson.Gson().toJson(session.me))
            .on("auth/signin-link/exchange", """{"attempt_grant":"owner-grant","expires_in":300}""")
        RuntimeEnvironment.setQualifiers("+w412dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val restoration = StateRestorationTester(compose)
        val writes = model.apiKeyCreateWrites(session)
        restoration.setContent { DossierMDTheme { ApiKeysScreen(repo, session, createWrites = writes) } }
        try {
            compose.awaitText("You have no API keys.")
            compose.onNodeWithText("Create API key").performClick()
            compose.awaitText("Current password")
            fill()
            if (ownerProof) {
                compose.onNodeWithText("Enter sign-in code").performScrollTo().performClick()
                compose.onNodeWithText("Sign-in code", substring = false).performTextInput("00000000000000000000000001")
                compose.onNodeWithText("Continue", substring = false).performScrollTo().performClick()
                compose.awaitText("Sign-in code accepted")
            }
            submit()
            compose.waitUntil { creates.get() == 1 }
            restoration.emulateSavedInstanceStateRestore()
            compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
            compose.runOnIdle { release.complete(Unit) }
            if (fails) {
                compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
                assertCredentialsCleared(withCode = false)
                compose.waitUntil { api.requests.count { it == "GET $PATH" } >= 2 }
                assertEquals(null, writes.token)
            } else {
                compose.awaitText("dmk_shown_once_1234")
                assertEquals("dmk_shown_once_1234", writes.token)
                compose.onNodeWithText("Done — I've saved it").performClick()
                assertEquals(null, writes.token)
            }
            assertEquals(1, creates.get())
            assertFalse(writes.form.busy)
        } finally { release.cancel() }
    }

    @Test fun delayedOrdinarySuccessSurvivesDialogRecreation() = recreateDuringCreate(false, false)
    @Test fun delayedOwnerSuccessSurvivesDialogRecreation() = recreateDuringCreate(true, false)
    @Test fun delayedOrdinaryFailureSurvivesDialogRecreation() = recreateDuringCreate(false, true)
    @Test fun delayedOwnerFailureSurvivesDialogRecreation() = recreateDuringCreate(true, true)

    @Test fun heldKeyIsScopedByFamilyAndClearedOnUserChange() {
        val session = testSession().copy(featureFlags = mapOf("public_api" to true))
        val repo = api.repository()
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        compose.renderScreen(heightDp = 900) { ApiKeysScreen(repo, session, createWrites = model.apiKeyCreateWrites(session)) }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key").performClick()
        compose.awaitText("Current password")
        fill()
        submit()
        compose.awaitText("dmk_shown_once_1234")
        val old = model.apiKeyCreateWrites(session)
        assertEquals(null, model.apiKeyCreateWrites(session.copy(activeFamilyId = "other-family")).token)
        assertEquals(null, model.apiKeyCreateWrites(session).token)
        assertEquals(null, old.token)
        model.apiKeyCreateWrites(session.copy(me = session.me.copy(id = "other-user")))
        assertEquals(null, old.token)
    }

    @Test fun heldKeyIsDiscardedOnSessionEnd() {
        val session = testSession().copy(featureFlags = mapOf("public_api" to true))
        val repo = api.repository()
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        compose.renderScreen(heightDp = 900) { ApiKeysScreen(repo, session, createWrites = model.apiKeyCreateWrites(session)) }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key").performClick()
        compose.awaitText("Current password")
        fill()
        submit()
        compose.awaitText("dmk_shown_once_1234")
        val old = model.apiKeyCreateWrites(session)
        compose.runOnIdle { model.logout() }
        compose.waitUntil { ShadowLooper.idleMainLooper(); model.auth == AuthState.LoggedOut }
        assertEquals(null, old.token)
        assertFalse(old.isOpen)
        assertEquals(null, model.apiKeyCreateWrites(session).token)
        compose.onNodeWithText("dmk_shown_once_1234").assertDoesNotExist()
    }

    @Test fun retiredCreateCannotDispatchAfterFamilyRoundtrip() {
        val session = testSession().copy(featureFlags = mapOf("public_api" to true))
        val model = compose.loggedInTestViewModel(api.repository(), session).also { vm = it }
        val old = model.apiKeyCreateWrites(session)
        model.apiKeyCreateWrites(session.copy(activeFamilyId = "other-family"))
        model.apiKeyCreateWrites(session)
        val credentials = ApiKeyCreateCredentials().also { it.password = "password" }
        compose.runOnIdle {
            old.open()
            old.create(model.repo, com.dossiermd.data.ApiTokenCreate("Dashboard", "password", family_id = FAMILY_ID), credentials) { false }
        }
        compose.waitUntil(10_000) { compose.waitForIdle(); !old.form.busy }
        assertEquals(0, posts())
        assertFalse(old.isOpen)
        assertEquals("", credentials.password)
    }

    @Test fun lateKeyAfterSessionEndCannotReappear() {
        api.onMethod(PATH, "POST", MINTED, statusCode = 201, bodyDelayMs = 1500)
        val session = testSession().copy(featureFlags = mapOf("public_api" to true))
        val repo = api.repository()
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        compose.renderScreen(heightDp = 900) { ApiKeysScreen(repo, session, createWrites = model.apiKeyCreateWrites(session)) }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key").performClick()
        compose.awaitText("Current password")
        fill()
        submit()
        compose.waitUntil { posts() == 1 }
        val old = model.apiKeyCreateWrites(session)
        val pendingForm = old.form
        compose.runOnIdle { model.logout() }
        compose.waitUntil { ShadowLooper.idleMainLooper(); model.auth == AuthState.LoggedOut }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); !pendingForm.busy }
        assertEquals(null, old.token)
        assertEquals(null, model.apiKeyCreateWrites(session).token)
        compose.onNodeWithText("dmk_shown_once_1234").assertDoesNotExist()
        assertEquals(1, posts())
    }

    @Test fun customAccessHintExplainsEmptyAndSelectedPermissions() {
        api.on("$PATH/scopes", """[{"key":"measurements:read","description":"Read measurements"},{"key":"measurements:write","description":"Log measurements"}]""")
        open()
        compose.onNodeWithText("Custom…", substring = false).performClick()
        compose.awaitText("measurements:read — Read measurements")
        compose.onNodeWithText("Pick exactly which permissions the key gets.").assertExists()
        compose.onNodeWithText("Pick at least one permission, or choose Read only.").assertExists()
        compose.onNodeWithText("measurements:read — Read measurements").performScrollTo().performClick()
        compose.onNodeWithText("Pick exactly which permissions the key gets.").assertExists()
        compose.onNodeWithText("Pick at least one permission, or choose Read only.").assertDoesNotExist()
    }

    @Test fun expiryAndAccessHintsExplainTheChoicesAndEmptyCustomPermissions() {
        api.on("$PATH/scopes", """[{"key":"measurements:read","description":"Read measurements"},{"key":"measurements:write","description":"Log measurements"}]""")
        open()
        compose.captureDialog("api-key-create-form-light")
        compose.onNodeWithText("Can look at data, can never change it. Recommended.").assertExists()
        compose.onNodeWithText("Read & write", substring = false).performClick()
        compose.onNodeWithText("Can also log readings, doses and events.").assertExists()
        compose.onNodeWithText("Custom…", substring = false).performClick()
        compose.onNodeWithText("Pick at least one permission, or choose Read only.").assertExists()
        compose.onNodeWithText("Advanced options", substring = true).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Expires", substring = false).performScrollTo().assertExists()
        compose.onNodeWithText("measurements:read — Read measurements").assertIsDisplayed()
        compose.onNodeWithText("measurements:write — Log measurements").assertIsDisplayed()
        compose.captureDialog("api-key-create-expiry-light")
    }

    @OptIn(ExperimentalMaterial3Api::class)
    @Test fun darkDoubleTextKeepsCredentialsAndRevealActionsReachable() {
        api.on("auth/2fa/status", """{"enabled":true}""")
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f, heightDp = 900) {
            // Match ReportsFinalDialogTest: the platform ripple isn't driven by the test clock.
            CompositionLocalProvider(LocalRippleConfiguration provides null) {
                StandaloneApiKeysScreen(repo, testSession().copy(featureFlags = mapOf("public_api" to true)))
            }
        }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key").performClick()
        compose.awaitText(FACTOR)
        compose.captureDialog("api-key-create-form-dark-large")
        fill(code = "abcd-1234")
        submit()
        compose.awaitText("dmk_shown_once_1234")
        compose.onNodeWithText("Copy API key").performScrollTo().assertIsDisplayed().performClick()
        compose.onNodeWithText("API key copied").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Done — I've saved it").assertIsDisplayed()
        compose.captureDialog("api-key-create-reveal-dark-large")
        val keyLayouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText("dmk_shown_once_1234").performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(keyLayouts) }
        assertEquals(FontFamily.Monospace, keyLayouts.single().layoutInput.style.fontFamily)
    }

    private companion object {
        const val PATH = "me/api-tokens"
        const val FACTOR = "Authenticator code or two-factor recovery code"
        const val MINTED = """{"id":"key-1","name":"Home dashboard","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"1234","token":"dmk_shown_once_1234","expires_at":null,"revoked_at":null,"last_used_at":null,"created_at":"2026-10-12T09:00:00Z"}"""
    }
}
