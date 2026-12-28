package com.dossiermd.ui

import androidx.compose.ui.test.ComposeTimeoutException
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.UsageOut
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

/**
 * Signing in had no deadline.
 *
 * The sign-in POST (then `auth/login`, now the OPAQUE finish) and the four session reads behind it
 * ran for as long as the network took, behind
 * a sign-in form whose every exit was disabled. The sharp case: once the POST answers, its tokens are
 * already on disk, so a stalled `/me` left the user on a dead sign-in screen for a session they held.
 *
 * MockWebServer's body delays run on the wall clock; the paused Robolectric main clock, which drives
 * the view model's deadlines, is pumped by the same elapsed time times [pumpMainClock]'s scale. Every
 * stall here is shorter than OkHttp's 10 s socket timeout, so only a deadline can end it in time.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SignInDeadlineTest {
    @get:Rule val sessionHarnessCleanup = com.dossiermd.ui.SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private lateinit var vm: MainViewModel
    private lateinit var vault: OfflineVault
    private var lastClockTick = System.nanoTime()

    private val tokens = """{"access_token":"fixture-access","refresh_token":"fixture-refresh"}"""

    /**
     * Stub the sign-in the app performs. It never posts to the legacy `auth/login`: the round is
     * the server-key check and the two OPAQUE steps ([onOpaqueSignIn]), and [body] is what the
     * second of them answers after [bodyDelayMs], which is where the token pair comes back.
     */
    private fun onSignIn(body: String = tokens, bodyDelayMs: Long = 0, before: () -> Unit = {}) =
        api.onOpaqueSignIn("fixture-password") {
            before()
            MockResponse().setHeader("Content-Type", "application/json").setBody(body)
                .setBodyDelay(bodyDelayMs, java.util.concurrent.TimeUnit.MILLISECONDS)
        }

    /** The request that answers a sign-in with its tokens. */
    private val signInPost = "POST auth/opaque/login/finish"

    /**
     * What a correct password leaves behind for the second step: this server's keys confirmed and
     * the unlock key held for [challenge]. Without them the second step sends nothing at all.
     */
    private fun passwordStepLeft(challenge: String) {
        onSignIn()
        com.dossiermd.security.VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 7 }, challenge)
    }

    /** Wait, on an unscaled clock, for the sign-in's tokens to be saved; then restart the clock. */
    private fun awaitSavedSignIn() {
        awaitOrFail(5_000, scale = 1, what = "login did not save credentials") { runBlocking { vm.repo.hasSession() } }
        lastClockTick = System.nanoTime()
    }

    private fun pumpMainClock(scale: Long = 1) {
        val now = System.nanoTime()
        val elapsed = (now - lastClockTick) / 1_000_000L
        lastClockTick = now
        ShadowLooper.idleMainLooper(elapsed * scale, java.util.concurrent.TimeUnit.MILLISECONDS)
    }

    private fun awaitOrFail(timeoutMs: Long, scale: Long, what: String, condition: () -> Boolean) {
        try {
            compose.waitUntil(timeoutMs) { pumpMainClock(scale); condition() }
        } catch (error: ComposeTimeoutException) {
            throw AssertionError(
                "$what: loggingIn=${vm.loggingIn}, auth=${vm.auth}, loginError=${vm.loginError}, " +
                    "restoreError=${vm.restoreError}, requests=${api.requests}",
                error,
            )
        }
    }

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
        vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        val repo = api.repository(vault)
        // Another test class may have left its session in the process-wide store.
        runSessionIo { repo.tokens.clear() }
        // No token is stored, so the cold start settles on the sign-in form before each test.
        vm = testViewModel(repo)
        compose.waitUntil(5_000) { pumpMainClock(); vm.auth == AuthState.LoggedOut }
    }

    @After fun teardown() {
        try { sessionHarnessCleanup.close() } finally {
            OfflineState.markOnline()
            resetOpaqueSignIn()
            if (::api.isInitialized) api.stop()
        }
    }

    @Test fun passwordAndFactorWaitsAreAnnouncedWhileOnlyTheirSubmitIsDisabled() {
        onSignIn()
        for (path in listOf("auth/opaque/login/start", "auth/2fa/verify")) api.onMethodResponse(path, "POST") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(429).setHeader("Content-Type", "application/json")
                .setHeader("Retry-After", "120").setBody("{}")
        }
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("maya@example.com")
        compose.onNodeWithText("Password", substring = false).performTextInput("entered-password")
        val wait = "Too many attempts. Try again in 2 minutes."
        compose.onNodeWithText("Sign in", substring = false).performClick()
        compose.waitUntil(5_000) { pumpMainClock(); !vm.loggingIn && vm.loginError != null }
        compose.onNodeWithText(wait).assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
        compose.onNodeWithText("Sign in", substring = false).assertIsNotEnabled()
        compose.onNodeWithText(OTHER_WAYS_TO_SIGN_IN).assertIsEnabled()
        compose.runOnIdle {
            com.dossiermd.security.VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 7 }, "challenge-1")
            vm.twofaChallenge = "challenge-1"
        }
        compose.onNodeWithText("Authentication code").performTextInput("123456")
        compose.onNodeWithText("Verify", substring = false).performClick()
        compose.waitUntil(5_000) { pumpMainClock(); !vm.loggingIn && !vm.authRetries.canRetry("factor") }
        compose.onNodeWithText(wait).assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
        compose.onNodeWithText("Verify", substring = false).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Back").assertIsEnabled()
    }

    private fun signIn() {
        compose.runOnIdle { vm.login("maya@example.com", "fixture-password") }
        lastClockTick = System.nanoTime()
    }

    // TWIN: SignInDeadlineTests.testCancelWithRefreshOnlyCredentialsLeavesNoSession.
    @Test fun cancelWithRefreshOnlyCredentialsLeavesNoSession() {
        onSignIn().on("me", Gson().toJson(testSession().me), bodyDelayMs = 9_800)
        signIn()
        awaitOrFail(5_000, scale = 1, what = "login did not save credentials") { runBlocking { vm.repo.hasSession() } }
        vm.repo.tokens.setMemoryTokens(null, "fixture-refresh")
        assertTrue(runBlocking { vm.repo.tokens.credentialState() } is com.dossiermd.data.CredentialLoadState.RefreshOnly)
        compose.runOnIdle { vm.cancelSignIn() }
        awaitOrFail(5_000, scale = 1, what = "cancel retained refresh-only credentials") {
            runBlocking { vm.repo.tokens.credentialState() } is com.dossiermd.data.CredentialLoadState.Absent
        }
        assertFalse(vm.loggingIn)
        assertEquals(AuthState.LoggedOut, vm.auth)
    }

    @Test fun aSignInWhosePostNeverAnswersGivesUpAtTheFormWriteDeadline() {
        onSignIn(bodyDelayMs = 9_000)
        signIn()
        // 20 s at this clock is 2.5 s of wall time; the POST would not answer for 9.
        awaitOrFail(6_000, scale = 8, what = "a POST that never answers held the sign-in form") { !vm.loggingIn }
        assertTrue(
            "the form says DossierMD could not be reached, not a raw socket error",
            vm.loginError.orEmpty().startsWith("Can't reach DossierMD"),
        )
        assertEquals(AuthState.LoggedOut, vm.auth)
        assertFalse("no tokens were saved", runBlocking { vm.repo.hasSession() })
    }

    @Test fun aSignInWhoseSessionReadStallsOpensLikeAColdStartInsteadOfTheSignInForm() {
        // The POST answers at once, so its tokens are saved; then /me never answers in time.
        onSignIn()
            .on("me", Gson().toJson(testSession().me), bodyDelayMs = 9_800)
        signIn()
        // The password round does real key stretching, so it runs on the unscaled clock; the
        // stalled read behind it is what the scaled clock measures.
        awaitSavedSignIn()
        // 20 s for the round and 20 s for the one read at this clock is 2 s of wall time. The read may
        // not take the whole 80 s budget of all four, which would be 5 s.
        awaitOrFail(4_000, scale = 20, what = "a stalled session read after a successful POST") {
            vm.auth == AuthState.Loading && vm.restoreError != null
        }
        assertFalse(vm.loggingIn)
        assertNull("this is not a sign-in failure", vm.loginError)
        assertTrue("the tokens the POST saved are kept", runBlocking { vm.repo.hasSession() })
    }

    /** A sign-in that saved its tokens and then failed to read the session: "Can't connect". */
    private fun signedInButUnreachable() {
        onSignIn().on("me", "{}", statusCode = 503)
        signIn()
        awaitOrFail(20_000, scale = 1, what = "the failed read did not reach \"Can't connect\"") {
            !vm.loggingIn && vm.restoreError != null
        }
        assertEquals(AuthState.Loading, vm.auth)
    }

    private fun answerSlowly() {
        api.on("me", Gson().toJson(testSession().me), bodyDelayMs = 1_000)
            .on("families/$FAMILY_ID/members", "[]", bodyDelayMs = 1_000)
            .on("feature-flags", "{}", bodyDelayMs = 1_000)
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()), bodyDelayMs = 1_000)
    }

    // Each answer takes 8 s on this clock: past a cold start's 4 s, inside one round trip's 20 s.
    // TWIN: iOS testTryAgainWaitsForASlowLink.
    @Test fun tryAgainWaitsForASlowLink() {
        signedInButUnreachable()
        answerSlowly()
        val reads = api.requests.count { it == "GET me" }
        compose.runOnIdle { vm.retryRestore(); vm.retryRestore() }
        lastClockTick = System.nanoTime()
        awaitOrFail(5_000, scale = 1, what = "Try again sent nothing") { api.requests.count { it == "GET me" } > reads }
        val until = System.nanoTime() + 300_000_000L
        awaitOrFail(3_000, scale = 1, what = "the clock stopped") { System.nanoTime() >= until }
        assertEquals("a second tap starts no second read", reads + 1, api.requests.count { it == "GET me" })
        assertTrue(vm.restoreRetrying)
        assertTrue("the screen and its Sign out stay up", vm.restoreError != null)
        awaitOrFail(20_000, scale = 8, what = "Try again gave up on a link that answers") { vm.auth is AuthState.LoggedIn }
        awaitOrFail(5_000, scale = 1, what = "the retry never ended") { !vm.restoreRetrying }
        assertNull(vm.restoreError)
    }

    // TWIN: iOS testTryAgainWaitsForASlowRefresh.
    @Test fun tryAgainWaitsForASlowRefresh() {
        signedInButUnreachable()
        answerSlowly()
        api.onMethodResponse("auth/refresh", "POST") {
            MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"access_token":"new-access","refresh_token":"new-refresh"}""")
                .setBodyDelay(1_000, java.util.concurrent.TimeUnit.MILLISECONDS)
        }
        vm.repo.tokens.setMemoryTokens(null, "fixture-refresh")
        compose.runOnIdle { vm.retryRestore() }
        lastClockTick = System.nanoTime()
        awaitOrFail(20_000, scale = 8, what = "Try again gave up on a refresh that answers") { vm.auth is AuthState.LoggedIn }
    }

    // TWIN: iOS testSignOutEndsARetryAtOnce.
    @Test fun signOutEndsARetryAtOnce() {
        signedInButUnreachable()
        api.on("me", Gson().toJson(testSession().me), bodyDelayMs = 9_800)
        val reads = api.requests.count { it == "GET me" }
        compose.runOnIdle { vm.retryRestore() }
        awaitOrFail(5_000, scale = 1, what = "Try again sent nothing") { api.requests.count { it == "GET me" } > reads }
        compose.runOnIdle { vm.signOutUnreachable() }
        awaitOrFail(5_000, scale = 1, what = "Sign out waited for the retry") { vm.auth == AuthState.LoggedOut }
        assertFalse(runBlocking { vm.repo.hasSession() })
        assertFalse(vm.restoreRetrying)

        signInAndSettle()
    }

    /** The retry's /me claims the entries held for this person, and its next read stalls. */
    @Test fun signOutDuringARetryWarnsAboutTheEntriesItClaimed() {
        runSessionIo {
            vault.setActiveScope("user-1", FAMILY_ID)
            vault.queue("user-1").enqueueNow(com.dossiermd.data.offline.OfflineQueue.PendingWrite("held", "measurement", FAMILY_ID, "measurements", "{}", 1L))
            vault.hold()
        }
        signedInButUnreachable()
        api.on("me", Gson().toJson(testSession().me)).on("families/$FAMILY_ID/members", "[]", bodyDelayMs = 9_800)
        compose.renderScreen { AppRootContent(vm, foregroundServices = false) }
        compose.onNodeWithText("Try again").performClick()
        awaitOrFail(5_000, scale = 1, what = "the retry did not get to its second read") { api.requests.contains("GET families/$FAMILY_ID/members") }
        compose.onNodeWithText("Sign out").performClick()
        compose.awaitText("Sign out?")
    }

    /**
     * Pins the controller's ruling that the deadline bounds the POST, not the whole sign-in: each
     * call answers in 8 s, so the POST is inside its 20 s but the POST and four reads together (40 s)
     * are not. A single bound on the whole sign-in, or the 4 s session bound, would bounce this.
     * Green before the fix too: there was no bound at all then.
     */
    @Test fun aSlowButWorkingLinkStillSignsIn() {
        onSignIn(bodyDelayMs = 1_000)
            .on("me", Gson().toJson(testSession().me), bodyDelayMs = 1_000)
            .on(
                "families/$FAMILY_ID/members",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
                bodyDelayMs = 1_000,
            )
            .on("feature-flags", "{}", bodyDelayMs = 1_000)
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()), bodyDelayMs = 1_000)
        signIn()
        // Both: onLoggedIn publishes `auth` and then reads a preference before the round's
        // `finally` clears loggingIn, so a check of `auth` alone can land between the two.
        awaitOrFail(20_000, scale = 8, what = "a slow but working link never finished signing in") {
            vm.auth is AuthState.LoggedIn && !vm.loggingIn
        }
        assertNull(vm.loginError)
    }

    private fun signInAndSettle() {
        onSignIn().on("me", Gson().toJson(testSession().me))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("feature-flags", "{}").on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()))
        signIn()
        awaitOrFail(20_000, scale = 1, what = "the sign-in never finished") {
            vm.auth is AuthState.LoggedIn && !vm.loggingIn
        }
    }

    // TWIN: iOS ReportScheduleSessionTests' duress case.
    @Test fun aNewSignInWithNoAppLockDoesNotShowTheOldLockAsOn() {
        signInAndSettle()
        compose.runOnIdle { vm.enablePinLock("246813", "135790") }
        awaitOrFail(20_000, scale = 1, what = "the PIN lock was not armed") { vm.pinLockEnabled }
        compose.runOnIdle { org.robolectric.util.ReflectionHelpers.callInstanceMethod<Any>(vm, "lockNow") }
        assertTrue(vm.locked)
        compose.runOnIdle { vm.unlockWithPin("135790") }
        awaitOrFail(20_000, scale = 1, what = "the signed-out app did not open") {
            !vm.unlocking && vm.auth == AuthState.LoggedOut
        }

        signInAndSettle()

        assertFalse("the new sign-in is saved without a lock", vm.repo.tokens.lockMode)
        assertFalse("a lock that is off is shown as on", vm.pinLockEnabled)
    }

    // TWIN: iOS ReportScheduleSessionTests' logout case.
    @Test fun aNewSignInShowsTheSavedAutoLockTime() {
        signInAndSettle()
        val initial = vm.lockTimeoutMinutes
        compose.runOnIdle { vm.setLockTimeout(0) }
        awaitOrFail(5_000, scale = 1, what = "the time was not saved") { runBlocking { vm.repo.tokens.lockTimeoutMinutes() } == 0 }
        compose.runOnIdle { vm.logout() }
        awaitOrFail(10_000, scale = 1, what = "the sign-out never finished") { vm.auth == AuthState.LoggedOut }

        signInAndSettle()

        assertEquals(initial, runBlocking { vm.repo.tokens.lockTimeoutMinutes() })
        assertEquals("the time from before the sign-out is still shown", initial, vm.lockTimeoutMinutes)
    }

    /**
     * A Cancel that lands after the POST answered. The POST has already saved its tokens, and on a
     * slow link the session read behind it is exactly when a user taps Cancel. The form came back
     * with those tokens still on disk, so the next cold start opened that account for whoever held
     * the phone. A signed-out screen must hold no session.
     */
    @Test fun cancellingASignInWhosePostAnsweredLeavesNoSessionBehind() {
        onSignIn()
            .on("me", Gson().toJson(testSession().me), bodyDelayMs = 9_000)
        signIn()
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("GET me") }
        assertTrue("precondition: the POST saved its tokens", runBlocking { vm.repo.hasSession() })

        compose.runOnIdle { vm.cancelSignIn() }

        assertFalse(vm.loggingIn)
        assertEquals(AuthState.LoggedOut, vm.auth)
        awaitOrFail(5_000, scale = 1, what = "a cancelled sign-in left its session on the device") {
            !runBlocking { vm.repo.hasSession() }
        }
        assertNull("nothing is refreshable either", runBlocking { vm.repo.tokens.refreshToken() })
    }

    // TWIN: iOS SignInDeadlineTests' cancel → new saved sign-in → recovery cases.
    @Test fun cancelledSavedSignInCanRetryThroughFailedReadToOfflineSession() {
        retryAfterCancelledSavedSignIn(stalled = false, cached = true)
    }

    @Test fun cancelledSavedSignInCanRetryThroughTimedOutReadToOfflineSession() {
        retryAfterCancelledSavedSignIn(stalled = true, cached = true)
    }

    @Test fun cancelledSavedSignInWithoutSnapshotCanRetryALiveRestoreAfterFailedRead() {
        retryAfterCancelledSavedSignIn(stalled = false, cached = false)
    }

    @Test fun cancelledSavedSignInWithoutSnapshotCanRetryALiveRestoreAfterTimedOutRead() {
        retryAfterCancelledSavedSignIn(stalled = true, cached = false)
    }

    private fun retryAfterCancelledSavedSignIn(stalled: Boolean, cached: Boolean) {
        val session = testSession()
        onSignIn()
            .on("me", Gson().toJson(session.me), bodyDelayMs = 9_000)
        signIn()
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("GET me") }
        assertTrue(runBlocking { vm.repo.hasSession() })
        compose.runOnIdle { vm.cancelSignIn() }
        awaitOrFail(5_000, scale = 1, what = "Cancel kept the abandoned session") {
            !runBlocking { vm.repo.hasSession() }
        }
        assertEquals(AuthState.LoggedOut, vm.auth)

        // The second POST is reached only after startSignIn joins the entire old cleanup,
        // including the vault wipe that follows token removal on another dispatcher.
        onSignIn(before = {
            if (cached) {
                vault.setActiveScope("user-1", FAMILY_ID)
                vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(session.me.copy(display_name = "Saved account")))
                vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, "[]")
                vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{}")
            }
        })
        api.on("me", Gson().toJson(session.me), statusCode = if (stalled) 200 else 503,
            bodyDelayMs = if (stalled) 9_800 else 0)
        signIn()
        // As above: the password round on the unscaled clock, the read behind it on the scaled one.
        awaitSavedSignIn()
        awaitOrFail(8_500, scale = if (stalled) 20 else 1, what = "the new saved login did not finish fallback") { !vm.loggingIn }
        assertTrue(runBlocking { vm.repo.hasSession() })
        assertNull(vm.loginError)
        if (cached) {
            assertEquals("Saved account", (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name)
        } else {
            assertEquals(AuthState.Loading, vm.auth)
            assertTrue(vm.restoreError.orEmpty().startsWith("Can't reach DossierMD"))
        }

        api.on("me", Gson().toJson(session.me.copy(display_name = "Live account")))
            .on("families/$FAMILY_ID/members", "[]")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()))
        if (!cached) {
            compose.runOnIdle { vm.retryRestore() }
            awaitOrFail(5_000, scale = 1, what = "live Retry did not open the saved session") {
                (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Live account"
            }
        }
        // Adoption alone used to succeed on Android, but the old ending flag disabled recovery.
        api.on("me", Gson().toJson(session.me.copy(display_name = "Recovered account")))
        compose.runOnIdle {
            vm.onAppForegrounded()
            OfflineState.markOffline(null)
            OfflineState.retry()
            vm.reloadSession()
        }
        awaitOrFail(5_000, scale = 1, what = "the new login kept the abandoned session's ending flag") {
            (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Recovered account"
        }
        assertNull(vm.restoreError)
        assertFalse(vm.loggingIn)
    }

    @Test fun twofaThrottlesAndExpiredChallengesUseTheRightStepAndCopy() {
        // Two minutes, because the copy counts down: a stalled second turns "1 minute" into "59 seconds".
        val throttle = """{"code":"rate_limited","message":"wait","retry_after_seconds":120}"""
        for ((status, detail) in listOf(429 to throttle, 401 to "challenge already used, sign in again",
            401 to "challenge expired, sign in again", 401 to "invalid challenge", 401 to "invalid code")) {
            val body = if (status == 429) """{"detail":$detail}""" else """{"detail":"$detail"}"""
            api.on("auth/2fa/verify", body, statusCode = status)
            compose.runOnIdle {
                vm.cancelTwofa()
                passwordStepLeft("fixture-challenge")
                vm.twofaChallenge = "fixture-challenge"
                vm.verifyTwofa("123456")
            }
            awaitOrFail(5_000, scale = 1, what = "2FA refusal did not finish") { !vm.loggingIn }
            if (detail == "invalid challenge" || detail.endsWith("sign in again")) {
                assertNull(vm.twofaChallenge)
                assertEquals("This sign-in attempt is no longer valid. Sign in again.", vm.loginError)
            } else {
                assertEquals("fixture-challenge", vm.twofaChallenge)
                assertEquals(if (status == 429) "Too many attempts. Try again in 2 minutes." else "Invalid code. Try again.", vm.loginError)
            }
            assertEquals(AuthState.LoggedOut, vm.auth)
            assertFalse(runBlocking { vm.repo.hasSession() })
        }
    }

    // TWIN: iOS SignInDeadlineTests.testAnAppliance401DoesNotDiscardTheTwofaChallenge.
    @Test fun anAppliance401DoesNotDiscardTheTwofaChallenge() {
        api.on("auth/2fa/verify", """{"detail":"invalid challenge"}""", statusCode = 401, contentType = "text/html")
        compose.runOnIdle {
            passwordStepLeft("fixture-challenge")
            vm.twofaChallenge = "fixture-challenge"
            vm.verifyTwofa("123456")
        }
        awaitOrFail(5_000, scale = 1, what = "appliance 2FA refusal did not finish") { !vm.loggingIn }
        assertEquals("fixture-challenge", vm.twofaChallenge)
        assertTrue(vm.loginError.orEmpty().startsWith("Can't reach DossierMD"))
        assertEquals(AuthState.LoggedOut, vm.auth)
        assertFalse(runBlocking { vm.repo.hasSession() })
    }

    @Test fun aStalledTwoFactorStepSaysItCouldNotReachDossierMDNotThatTheCodeIsWrong() {
        api.on("auth/2fa/verify", tokens, bodyDelayMs = 9_000)
        compose.runOnIdle {
            passwordStepLeft("fixture-challenge")
            vm.twofaChallenge = "fixture-challenge"
            vm.verifyTwofa("123456")
        }
        lastClockTick = System.nanoTime()
        awaitOrFail(6_000, scale = 8, what = "a 2FA step that never answers held the form") { !vm.loggingIn }
        assertTrue(
            "a code the server never saw is not an invalid code",
            vm.loginError.orEmpty().startsWith("Can't reach DossierMD"),
        )
        assertEquals("the user stays on the 2FA step", "fixture-challenge", vm.twofaChallenge)
    }

    /** The code was answered and the round then ran out fetching its keys: the code is spent, so the
     *  round starts again from the password. */
    @Test fun aSecondStepThatRunsOutFetchingItsKeysStartsAgain() {
        compose.runOnIdle {
            passwordStepLeft("fixture-challenge")
            api.on("auth/2fa/verify", tokens).on("auth/vault-keys", "{}", bodyDelayMs = 9_000)
            vm.twofaChallenge = "fixture-challenge"
            vm.verifyTwofa("123456")
        }
        awaitOrFail(5_000, scale = 1, what = "the code was never answered") { api.requests.contains("GET auth/vault-keys") }
        lastClockTick = System.nanoTime()
        awaitOrFail(6_000, scale = 8, what = "a stalled key read held the form") { !vm.loggingIn }
        assertNull(vm.twofaChallenge)
        assertTrue(vm.loginError.orEmpty().startsWith("Can't reach DossierMD"))
        assertFalse(runBlocking { vm.repo.hasSession() })
    }

    /** The 2FA step's Back used to return to a password form still busy with the verification. */
    @Test fun backFromAStalledTwoFactorStepGivesThePasswordFormBack() {
        api.on("auth/2fa/verify", tokens, bodyDelayMs = 9_000)
        compose.runOnIdle {
            passwordStepLeft("fixture-challenge")
            vm.twofaChallenge = "fixture-challenge"
            vm.verifyTwofa("123456")
        }
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("POST auth/2fa/verify") }
        compose.runOnIdle {
            vm.cancelTwofa()
            assertFalse("Back must abandon the verification in flight", vm.loggingIn)
            assertNull(vm.twofaChallenge)
        }
    }

    @Test fun aRegionSwitchStopsASignInInFlight() {
        onSignIn(bodyDelayMs = 9_000)
        signIn()
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains(signInPost) }
        val original = ApiEnvironment.current
        val other = if (original == ApiEnv.PROD_US) ApiEnv.PROD_EU else ApiEnv.PROD_US
        try {
            compose.runOnIdle {
                vm.switchEnvironment(other)
                assertFalse("the sign-in belonged to the previous server", vm.loggingIn)
            }
            compose.waitUntil(5_000) { pumpMainClock(); vm.apiEnv == other }
        } finally {
            ApiEnvironment.set(original)
            runBlocking { vm.repo.tokens.setApiServer(original.id, null) }
        }
    }

    /**
     * T154: "Send reset link" had no deadline. While the request was in flight, it and "Forgot
     * password?" stayed disabled for as long as OkHttp waited, which on a trickle or a DNS black
     * hole is indefinitely. The request is now bounded at the form-write deadline.
     */
    @Test fun aResetLinkRequestThatNeverAnswersFreesTheControlsAtTheFormDeadline() {
        // Retrofit never reads the body of a `Unit` success, so a delayed 200 answers at once; it
        // does buffer an error body, so a 503 whose body trickles in keeps the call on the wire.
        api.on("auth/request-reset", """{"detail":"slow"}""", statusCode = 503, bodyDelayMs = 9_000)
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Email", substring = false).performTextInput("maya@example.com")
        compose.onNodeWithText("Forgot password?", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Send reset link", substring = false).performScrollTo().performClick()
        lastClockTick = System.nanoTime()
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("POST auth/request-reset") }
        // The screen's own scope runs on the compose clock, not the main looper, so pump that one:
        // 20 s at this clock is 2.5 s of wall time; the request would not answer for 9.
        var composeTick = System.nanoTime()
        awaitOrFail(6_000, scale = 8, what = "a reset request that never answers held the form") {
            val now = System.nanoTime()
            compose.mainClock.advanceTimeBy((now - composeTick) / 1_000_000L * 8)
            composeTick = now
            compose.onAllNodesWithText("Send reset link", substring = false).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Send reset link", substring = false).assertIsEnabled()
        compose.onNodeWithText("DossierMD didn't answer in time. Try again.", substring = false).assertExists()
    }
}
