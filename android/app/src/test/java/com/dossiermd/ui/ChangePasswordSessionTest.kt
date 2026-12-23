package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.ChangePasswordRequest
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Network
import com.dossiermd.data.PinLock
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.health.HealthConnectManager
import com.google.gson.Gson
import com.google.gson.JsonParser
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.Authenticator
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import org.robolectric.util.ReflectionHelpers
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * A password change must not end THIS device's session.
 *
 * The server bumps `token_version` on a password change, which kills every token the account holds —
 * the caller's own included. It now answers with a fresh pair minted under the new version. Before,
 * the app ignored the answer and kept its dead tokens, so its next request 401'd, the refresh was
 * refused as DossierMD's own JSON 401, and the app signed out and wiped the offline vault and the
 * queue of entries not yet sent — for changing a password, on a network that worked.
 *
 * The pair is published the way a refresh publishes one (`TokenStore.saveRefreshed`): the same
 * login continues, it is not a new sign-in.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ChangePasswordSessionTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private var api: FakeApi? = null
    private var vm: MainViewModel? = null
    private val ctx get() = RuntimeEnvironment.getApplication()

    @After fun teardown() {
        // With the main looper turning: a view model can leave a preference write queued on Main,
        // and a `runBlocking` clear behind it wedges the fork (ScreenHarness.clearSessionStore).
        try {
            sessionHarnessCleanup.close()
            compose.clearSessionStore(TokenStore(ctx))
        } finally {
            OfflineState.markOnline()
            ActivePerson.memberId = null
            api?.stop()
            server.shutdown()
        }
    }

    private fun json(code: Int, body: String) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    /**
     * Over the app's real request pipeline (its auth interceptor stamps the stored access token),
     * against a server that refuses the pre-change tokens as the real one does. The authenticator
     * is removed because its refresh client is pinned to the build's API environment, not this
     * server: without it, a stale token surfaces as the server's own 401 — in the app, the refused
     * refresh that ends the session.
     */
    @Test fun thePasswordChangesAnswerCarriesTheSessionOn() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when (request.path) {
                "/auth/change-password" ->
                    json(200, """{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}""")
                "/me" ->
                    if (request.getHeader("Authorization") == "Bearer new-access") {
                        json(200, """{"id":"user-1","email":"robert@example.com","display_name":"Robert Ellison","units":[]}""")
                    } else {
                        json(401, """{"detail":"session expired, please sign in again"}""")
                    }
                else -> json(404, """{"detail":"Not Found"}""")
            }
        }
        val tokens = TokenStore(ctx, apiBase = { server.url("/").toString() })
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val signedIn = requireNotNull(tokens.refreshOwner()).generation
        var rejected = false
        val client = Network.build(tokens).api.newBuilder().authenticator(Authenticator.NONE).build()
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .client(client)
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val repo = DossierMDRepository(service, tokens, HealthConnectManager(ctx)).also { SessionHarnessCleanupRule.own(it) }
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { rejected = true }

        runBlocking {
            repo.changePassword(ChangePasswordRequest("the-current-one", "a-new-password-123"))
            repo.api.me()
        }

        assertEquals("Bearer old-access", server.takeRequest().getHeader("Authorization"))
        assertEquals(
            "the next call must carry the pair the password change returned",
            "Bearer new-access",
            server.takeRequest().getHeader("Authorization"),
        )
        assertEquals("a later refresh must send the new refresh token", "new-refresh", tokens.refreshBlocking())
        assertEquals("the same login continues; it is not a new sign-in", signedIn, requireNotNull(tokens.refreshOwner()).generation)
        assertFalse("no rejection may run", rejected)
        assertFalse(tokens.isCurrentRejection())
    }

    /** The dialog is the caller: its Save publishes the pair before it closes. */
    @Test fun theDialogSavesThePairItWasGiven() {
        val fake = FakeApi().onMethod(
            "auth/change-password",
            "POST",
            """{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}""",
        ).also { api = it }
        val repo = fake.repository()
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        var dismissed = 0
        compose.renderScreen { ChangePasswordDialog(repo) { dismissed++ } }

        compose.onNodeWithText("Current password").performTextInput("the-current-one")
        compose.onNodeWithText("New password").performTextInput("a-new-password-123")
        compose.onNodeWithText("Save").performClick()
        compose.waitUntil(10_000) { dismissed == 1 }

        assertEquals("new-access", repo.tokens.accessBlocking())
        assertEquals("new-refresh", repo.tokens.refreshBlocking())
    }

    /** A 204 changed the password but sent no tokens: the only way on is signing in again, and a
     *  declined sign-out warning leaves the dialog there, never a form to send again. */
    @Test fun aChangeWithoutTokensOffersOnlySigningInAgain() {
        val fake = FakeApi().onMethod("auth/change-password", "POST", "", statusCode = 204).also { api = it }
        val repo = fake.repository()
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        var asked = 0
        var dismissed = 0
        compose.renderScreen { ChangePasswordDialog(repo, onSignInAgain = { asked++ }) { dismissed++ } }

        compose.onNodeWithText("Current password").performTextInput("the-current-one")
        compose.onNodeWithText("New password").performTextInput("a-new-password-123")
        compose.onNodeWithText("Save").performClick()
        compose.waitUntil(10_000) { asked == 1 }

        compose.awaitText(PASSWORD_CHANGED_SIGN_IN_AGAIN)
        compose.onNodeWithText("Save").assertDoesNotExist()
        compose.onNodeWithText("Cancel").assertDoesNotExist()
        compose.onNodeWithText("Sign in again").performClick()
        compose.runOnIdle { assertEquals(2, asked); assertEquals(0, dismissed) }
    }

    /** A change that could not reach DossierMD must not blame the user's current password. */
    @Test fun anUnreachableServerIsNotBlamedOnTheCurrentPassword() {
        val fake = FakeApi().onMethod("auth/change-password", "POST", """{"detail":"Service unavailable"}""", statusCode = 503)
            .also { api = it }
        val repo = fake.repository()
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        compose.renderScreen { ChangePasswordDialog(repo) {} }

        compose.onNodeWithText("Current password").performTextInput("the-current-one")
        compose.onNodeWithText("New password").performTextInput("a-new-password-123")
        compose.onNodeWithText("Save").performClick()

        compose.awaitText(COULD_NOT_CONFIRM)
        assertEquals("old-refresh", repo.tokens.refreshBlocking())
    }

    // --- What a failed change says ----------------------------------------------
    //
    // The server commits the change BEFORE it answers, so an answer that never arrived, or one we
    // could not read, says nothing about whether the password changed. Only DossierMD's own JSON 4xx
    // refused it up front. The strings are iOS AccountDialogs.swift changePasswordFailureMessage's.

    @Test fun aRateLimitedPasswordChangeShowsTheServerDetail() {
        val error = retrofit2.HttpException(retrofit2.Response.error<Any>(429,
            """{"detail":"Too many attempts. Please wait a moment and try again."}"""
                .toResponseBody("application/json".toMediaType())))
        assertEquals("Too many attempts. Try again in 1 minute.", changePasswordFailureMessage(error))
        assertFalse(outcomeUnknown(error))
    }

    private val COULD_NOT_CONFIRM =
        "We couldn't confirm the change. If you get signed out, sign in with your new password; otherwise try again."
    private val CHANGED_SIGN_IN_AGAIN = "Your password was changed. Sign in again with your new password."
    private val CHECK_CURRENT = "Couldn't change password — check your current one."

    /** A real repository over [server], answered by [answer]; for the shapes FakeApi cannot serve
     *  (an HTML body, a dropped socket, a gated answer). */
    private fun repoOver(vault: OfflineVault? = null, answer: (RecordedRequest) -> MockResponse): DossierMDRepository {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = answer(request)
        }
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val tokens = TokenStore(ctx, apiBase = { server.url("/").toString() })
        return DossierMDRepository(service, tokens, HealthConnectManager(ctx), vault = vault,
            refreshClients = Network.build(tokens, server.url("/").toString())).also { SessionHarnessCleanupRule.own(it) }
    }

    private fun typeAndSave() {
        compose.onNodeWithText("Current password").performTextInput("the-current-one")
        compose.onNodeWithText("New password").performTextInput("a-new-password-123")
        compose.onNodeWithText("Save").performClick()
    }

    @Test fun aPolicyRefusalFocusesTheNewPasswordAndRetainsTheFormSessionVaultAndQueue() {
        val key = SecretKeySpec(ByteArray(32) { 7 }, "AES")
        val vault = OfflineVault(tmp.newFolder("policy-vault")) { key }
        val requests = mutableListOf<String?>()
        val repo = repoOver(vault) { request ->
            synchronized(requests) { requests.add(request.path) }
            json(422, """{"detail":{"code":"password_length","field":"new_password","message":"untrusted"}}""")
        }
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        val generation = requireNotNull(repo.tokens.refreshOwner()).generation
        var rejected = false
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(repo.tokens) { rejected = true }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, "[]")
        runBlocking {
            requireNotNull(repo.offlineQueue()).enqueue(OfflineQueue.PendingWrite(
                idempotencyKey = "policy-queued", kind = "measurement", familyId = FAMILY_ID,
                pathSuffix = "measurements", bodyJson = "{}", capturedAtEpochMs = 1_788_851_100_000L,
            ))
        }
        var dismissed = false
        compose.renderScreen { ChangePasswordDialog(repo) { dismissed = true } }
        compose.awaitText(AuthMessages.PASSWORD_HINT)
        compose.onNodeWithText("Current password").performTextInput("the-current-one")
        compose.onNodeWithText("New password").performTextInput("short")
        compose.onNodeWithText("Save").performClick()
        compose.awaitText(AuthMessages.PASSWORD_LENGTH_MESSAGE)
        compose.onNodeWithText(AuthMessages.PASSWORD_LENGTH_MESSAGE, useUnmergedTree = true)
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Assertive))
        compose.onNodeWithText("New password").assertIsFocused()
        compose.onNodeWithText("short").assertExists()
        compose.onNodeWithText("the-current-one").assertExists()
        assertFalse(dismissed)
        assertFalse(rejected)
        assertEquals("old-access", repo.tokens.accessBlocking())
        assertEquals("old-refresh", repo.tokens.refreshBlocking())
        assertEquals(generation, requireNotNull(repo.tokens.refreshOwner()).generation)
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
        assertEquals("[]", vault.read("user-1", FAMILY_ID, VaultDatasets.MEMBERS)?.first)
        assertEquals(1, runBlocking { repo.offlineQueue()!!.snapshot().size })
        // The form reads the 2FA status once to know whether a passkey step is needed.
        assertEquals(listOf("/auth/change-password"), synchronized(requests) { requests.filter { it != "/auth/2fa/status" } })
    }

    /** A server from before the pair was added answers 204: the password DID change, and this
     *  device's tokens are revoked. "Check your current one" sent people back to a retired one. */
    @Test fun anOldServers204SaysThePasswordChanged() {
        val repo = FakeApi().onMethod("auth/change-password", "POST", "", statusCode = 204).also { api = it }.repository()
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        compose.renderScreen { ChangePasswordDialog(repo) {} }

        typeAndSave()

        compose.awaitText(CHANGED_SIGN_IN_AGAIN)
    }

    /** A captive portal's or proxy's HTML 200 is not DossierMD's answer: the change may or may not
     *  have happened, and nothing is published. */
    @Test fun anHtml200IsAnUnknownOutcome() {
        val repo = repoOver {
            MockResponse().setResponseCode(200).setHeader("Content-Type", "text/html; charset=utf-8")
                .setBody("<html><body>Sign in to this network</body></html>")
        }
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        compose.renderScreen { ChangePasswordDialog(repo) {} }

        typeAndSave()

        compose.awaitText(COULD_NOT_CONFIRM)
        assertEquals("old-refresh", repo.tokens.refreshBlocking())
    }

    /** A 5xx and a connection lost after the request was sent both leave the outcome unknown. */
    @Test fun a500AndADroppedSocketAreUnknownOutcomes() {
        val calls = AtomicInteger()
        val repo = repoOver {
            if (calls.incrementAndGet() == 1) json(500, """{"detail":"Internal Server Error"}""")
            else MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        }
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        var round by mutableStateOf(0)
        compose.renderScreen { key(round) { ChangePasswordDialog(repo) {} } }

        typeAndSave()
        compose.awaitText(COULD_NOT_CONFIRM)

        compose.runOnIdle { round++ } // a fresh dialog, so the copy below is the second attempt's
        typeAndSave()
        compose.waitUntil(20_000) { calls.get() >= 2 && compose.countOf(COULD_NOT_CONFIRM) > 0 }
        assertEquals("old-refresh", repo.tokens.refreshBlocking())
    }

    /** DossierMD's own refusal (the backend answers a wrong current password with a JSON 403) is
     *  the one failure that may blame the current password. */
    @Test fun aJson403SaysCheckYourCurrentOne() {
        val repo = FakeApi().onMethod(
            "auth/change-password",
            "POST",
            """{"detail":"current password is incorrect"}""",
            statusCode = 403,
        ).also { api = it }.repository()
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        compose.renderScreen { ChangePasswordDialog(repo) {} }

        typeAndSave()

        compose.awaitText(CHECK_CURRENT)
    }

    // --- The change outlives its caller ----------------------------------------

    private val newPair = """{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}"""

    /** Cancel stays enabled while Save is pending. Once the server has committed, the pair in its
     *  answer is the only live credential, so closing the dialog must not abandon it. */
    @Test fun aDialogClosedMidChangeStillSavesThePair() {
        val arrived = CountDownLatch(1)
        val release = CountDownLatch(1)
        val repo = repoOver {
            arrived.countDown()
            release.await(10, TimeUnit.SECONDS)
            json(200, newPair)
        }
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        var open by mutableStateOf(true)
        compose.renderScreen { if (open) ChangePasswordDialog(repo) { open = false } }
        try {
            typeAndSave()
            assertTrue("the change never reached the server", arrived.await(10, TimeUnit.SECONDS))
            compose.onNodeWithText("Cancel").performClick()
            compose.runOnIdle { assertFalse("the dialog is still open", open) }
        } finally {
            release.countDown()
        }

        compose.waitUntil(10_000) { repo.tokens.refreshBlocking() == "new-refresh" }
        assertEquals("new-access", repo.tokens.accessBlocking())
    }

    /** A sign-out and another sign-in that land while the change is on the wire win: the old
     *  account's pair must never be written over the new login, nor the change reported as saved. */
    @Test fun aSignInDuringTheChangeKeepsTheNewLogin() {
        val arrived = CountDownLatch(1)
        val release = CountDownLatch(1)
        val repo = repoOver {
            arrived.countDown()
            release.await(10, TimeUnit.SECONDS)
            json(200, newPair)
        }
        runBlocking { repo.tokens.save(TokenPair("old-access", "old-refresh")) }
        val outcome = AtomicReference<Result<Unit>?>()
        val change = Thread {
            outcome.set(runCatching { runBlocking { repo.changePassword(ChangePasswordRequest("the-current-one", "a-new-password-123")) } })
        }
        change.start()
        try {
            assertTrue("the change never reached the server", arrived.await(10, TimeUnit.SECONDS))
            runBlocking { repo.tokens.save(TokenPair("other-access", "other-refresh")) }
        } finally {
            release.countDown()
        }
        val signedIn = requireNotNull(repo.tokens.refreshOwner()).generation
        change.join(10_000)

        assertTrue("got ${outcome.get()}", outcome.get()?.exceptionOrNull() is java.io.IOException)
        assertEquals("other-refresh", repo.tokens.refreshBlocking())
        assertEquals("other-access", repo.tokens.accessBlocking())
        assertEquals("the new login was replaced", signedIn, requireNotNull(repo.tokens.refreshOwner()).generation)
    }

    // --- With the PIN lock armed --------------------------------------------------------

    /**
     * In lock mode the new pair lives in memory only, and the PIN blob on disk held the pre-change
     * refresh token, which the change had revoked. So the next idle lock and PIN unlock refreshed
     * with it, got DossierMD's JSON 401 `revoked`, and signed out, wiping the vault and the unsent
     * queue. The unlock's PIN is held for the unlocked session, so the change's publish re-seals.
     */
    @Test fun aPinLockedPasswordChangeSurvivesTheNextLockAndUnlock() {
        OfflineState.markOnline()
        val pin = "246813"
        val sealed = "header.payload.signature" // Legacy prepare-server fixture.
        val post = "post.change.token"
        val session = testSession()
        // Like the real server: after the change, only the pair it answered with may refresh.
        val accepted = AtomicReference(setOf(sealed))
        val refreshedWith = java.util.concurrent.ConcurrentLinkedQueue<String>()
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        val repo = repoOver(vault) { request ->
            val path = request.path.orEmpty().substringBefore('?').trimStart('/')
            when {
                path == "auth/refresh" -> {
                    val token = JsonParser.parseString(request.body.readUtf8()).asJsonObject["refresh_token"].asString
                    refreshedWith.add(token)
                    if (token in accepted.get()) {
                        json(200, """{"access_token":"access-for-$token","refresh_token":"$token","token_type":"bearer"}""")
                    } else {
                        json(401, """{"detail":{"code":"revoked","message":"Please sign in again."}}""")
                    }
                }
                path == "auth/change-password" -> {
                    accepted.set(setOf(post))
                    json(200, """{"access_token":"post-access","refresh_token":"$post","token_type":"bearer"}""")
                }
                path == "me" -> json(200, Gson().toJson(session.me))
                path == "families/$FAMILY_ID/usage" -> json(200, """{"members_used":1,"users_used":1}""")
                path == "families/$FAMILY_ID/members" ->
                    json(200, """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
                path == "feature-flags" -> json(200, "{}")
                request.method == "GET" -> json(200, "[]")
                // The queued entry must still be there at the end: nothing it could replay to answers.
                else -> json(503, """{"detail":"Service unavailable"}""")
            }
        }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(session.me))
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
        vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{}")
        runBlocking {
            com.dossiermd.data.NativeRefreshFixtures.armPinSession(repo.tokens, TokenPair("old-access", sealed), pin)
            repo.tokens.clearMemory()
            requireNotNull(repo.offlineQueue()).enqueue(
                OfflineQueue.PendingWrite(
                    idempotencyKey = "queued-key-0",
                    kind = "measurement",
                    familyId = FAMILY_ID,
                    pathSuffix = "measurements",
                    bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":70}""",
                    capturedAtEpochMs = 1_788_851_100_000L,
                ),
            )
        }
        fun sealedPlaintext(): String? =
            runBlocking { repo.tokens.pinSealedRefresh() }?.let { PinLock.open(pin, it) }?.let {
                com.dossiermd.data.CredentialRecord.decodeUnlocked(String(it), server.url("/").toString()).refresh_token
            }

        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.locked }
        model.unlockWithPin(pin)
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.unlocking && model.auth is AuthState.LoggedIn }
        assertEquals("The unlock must mint at the fixture before changing the password",
            "access-for-$sealed", runBlocking { repo.tokens.accessToken() })

        // Off the main thread, with the looper turning, as the dialog's coroutine runs it.
        val changed = AtomicReference<Result<Unit>?>()
        Thread {
            changed.set(runCatching { runBlocking { repo.changePassword(ChangePasswordRequest("the-current-one", "a-new-password-123")) } })
        }.start()
        compose.waitUntil(15_000) { ShadowLooper.idleMainLooper(); changed.get() != null }
        changed.get()!!.getOrThrow()
        // Checked publication has already sealed the complete successor off Main.
        compose.waitUntil(15_000) { ShadowLooper.idleMainLooper(); sealedPlaintext() == post }

        ReflectionHelpers.callInstanceMethod<Any>(model, "lockNow")
        assertTrue(model.locked)
        model.unlockWithPin(pin)
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.unlocking && !model.locked }

        assertEquals("the unlock after the change refreshed with a revoked token", post, refreshedWith.last())
        assertTrue("the unlock after a password change signed out", model.auth is AuthState.LoggedIn)
        assertEquals(post, runBlocking { repo.tokens.refreshToken() })
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
        assertEquals("the unsent entry was lost", 1, runBlocking { repo.offlineQueue()?.snapshot()?.size ?: 0 })
    }
}
