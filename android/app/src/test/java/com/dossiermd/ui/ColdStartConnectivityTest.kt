package com.dossiermd.ui

import android.net.ConnectivityManager
import com.dossiermd.awaitWithTimeout
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Me
import com.dossiermd.data.PinLock
import com.dossiermd.data.TokenPair
import com.dossiermd.data.UsageOut
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import org.robolectric.shadows.ShadowNetwork
import org.robolectric.util.ReflectionHelpers
import androidx.compose.ui.test.junit4.v2.createComposeRule

/**
 * The cold start and the network the phone already knows about,
 * and the lock a cold start opens behind.
 *
 * Measured on the owner's phone: with no signal, a cold start spent ~4 s on a `/me` attempt that
 * could only run out [OfflinePolicy.SESSION_DEADLINE_MS] before it opened the vault, and the
 * shell's foreground hook then started a full vault sweep and a widget refresh against the same
 * dead network. The platform knew both times.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ColdStartConnectivityTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault
    private var vm: MainViewModel? = null
    private val session = testSession()
    private val pin = "246813"

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
            .on("me", Gson().toJson(session.me))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()))
        vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        repo = api.repository(vault)
    }

    @After fun teardown() {
        vm?.onAppBackgrounded()
        try {
            compose.clearSessionStore(repo.tokens)
        } finally {
            OfflineState.markOnline()
            ActivePerson.memberId = null
            resetOpaqueSignIn()
            api.stop()
        }
    }

    private fun seedVault() {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(session.me))
        vault.write(
            "user-1",
            FAMILY_ID,
            VaultDatasets.MEMBERS,
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
        )
        vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{}")
    }

    private fun holdSession() = runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }

    private fun coldStart(networkValidated: Boolean): MainViewModel =
        testViewModel(repo) { networkValidated }.also { vm = it }

    private fun waitFor(timeoutMs: Long = 5_000, condition: () -> Boolean) =
        compose.waitUntil(timeoutMs) { ShadowLooper.idleMainLooper(); condition() }

    // --- F6a: the restore() pre-check --------------------------------------------------------

    @Test fun withNoValidatedNetworkTheColdStartOpensFromTheVaultWithoutAskingForTheSession() {
        seedVault()
        holdSession()
        // Were `/me` attempted, it would hold the cold start for the whole session deadline: the
        // main clock never moves in this test, so only a skipped attempt can reach LoggedIn.
        api.on("me", Gson().toJson(session.me), bodyDelayMs = 30_000)

        val model = coldStart(networkValidated = false)
        waitFor { model.auth is AuthState.LoggedIn }

        assertFalse("the session read was attempted: ${api.requests}", api.requests.contains("GET me"))
        assertTrue("no request at all belongs on this path: ${api.requests}", api.requests.isEmpty())
        assertTrue("it opened from the vault, so the app says it is offline", OfflineState.offline)
        // Only a skipped attempt: the session is kept, so recovery can finish the restore later.
        assertNotNull("the session was cleared", runBlocking { repo.tokens.refreshToken() })
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
    }

    @Test fun withAValidatedNetworkTheColdStartStillAsksForTheSessionFirst() {
        seedVault()
        holdSession()

        val model = coldStart(networkValidated = true)
        waitFor { model.auth is AuthState.LoggedIn }

        assertEquals("GET me", api.requests.first())
        assertFalse("a live session opened the app, so it is online", OfflineState.offline)
    }

    /** With nothing in the vault to open, skipping the attempt could only show "can't reach" sooner
     *  — and that screen never retries by itself, while a network that is merely not validated YET
     *  (just after boot or joining Wi-Fi) usually answers. So the attempt runs. */
    @Test fun withNoSnapshotToOpenTheColdStartStillAsksForTheSession() {
        holdSession()

        val model = coldStart(networkValidated = false)
        waitFor { model.auth is AuthState.LoggedIn }

        assertEquals("GET me", api.requests.first())
        assertNull(model.restoreError)
    }

    private fun seedUnopenableMe() {
        vault.setActiveScope("user-1", FAMILY_ID)
        java.io.File(tmp.root, "user-1/$FAMILY_ID").mkdirs()
        java.io.File(tmp.root, "user-1/$FAMILY_ID/${VaultDatasets.ME}.bin").writeBytes(ByteArray(64) { 7 })
    }

    /** A `me.bin` that is on disk (so the pre-check skips) but cannot be
     *  opened went straight to "can't reach", which never retries by itself — on a network that is
     *  often merely not validated YET. The skip now falls through to the session attempt. */
    @Test fun anUnopenableSnapshotFallsThroughToTheSessionAttempt() {
        seedUnopenableMe()
        holdSession()

        val model = coldStart(networkValidated = false)
        waitFor { model.auth is AuthState.LoggedIn || model.restoreError != null }

        assertNull("an unopenable snapshot went straight to can't reach", model.restoreError)
        assertTrue(model.auth is AuthState.LoggedIn)
        assertEquals("GET me", api.requests.first())
    }

    /** "Can't reach" must not stay up for good on a network that works but that the platform never
     *  validated: the Retry the user taps always tries the network. Reached here through a snapshot
     *  that cannot be opened and a session read that fails; by the Retry the snapshot opens again,
     *  so only a Retry that ignores the platform's verdict asks `/me` a second time. */
    @Test fun theRetryAfterCantReachAsksTheNetworkWhateverThePlatformSays() {
        seedUnopenableMe()
        holdSession()
        api.on("me", """{"detail":"down"}""", statusCode = 503)

        val model = coldStart(networkValidated = false)
        waitFor { model.restoreError != null }
        assertEquals(1, api.requests.count { it == "GET me" })

        seedVault()
        val liveMe = session.me.copy(display_name = "Live account")
        api.on("me", Gson().toJson(liveMe))
        val raw = repo.rawApi
        val retryRead = CompletableDeferred<Unit>()
        val releaseRetry = CompletableDeferred<Unit>()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun me(): Me {
                val result = raw.me()
                if (retryRead.complete(Unit)) releaseRetry.awaitWithTimeout()
                return result
            }
        })
        try {
            model.retryRestore()
            waitFor { retryRead.isCompleted || model.auth is AuthState.LoggedIn }
            assertTrue("Retry must ask the network before opening the readable snapshot", retryRead.isCompleted)
            assertEquals("Retry adopted the vault while its live read was pending", AuthState.Loading, model.auth)
            // LoggedIn awaits reminder adoption before LoggedIn; the scheduled vault sweep may
            // already ask /me again by then. Count the restore reads while its response is held.
            assertEquals("the Retry did not make exactly one live read: ${api.requests}", 2, api.requests.count { it == "GET me" })
        } finally {
            releaseRetry.complete(Unit)
        }
        waitFor { model.auth is AuthState.LoggedIn }
        assertEquals(liveMe, (model.auth as AuthState.LoggedIn).session.me)
        assertFalse("the live Retry left the app offline", OfflineState.offline)
    }

    // --- F6b: the connectivity monitor belongs to the view model -----------------------------

    private fun monitorCallback(): ConnectivityManager.NetworkCallback {
        val manager = RuntimeEnvironment.getApplication().getSystemService(ConnectivityManager::class.java)
        return shadowOf(manager).networkCallbacks.single()
    }

    @Test fun theConnectivityMonitorRunsBeforeAnyShellAndMarksALostNetworkOffline() {
        val model = compose.loggedInTestViewModel(repo).also { vm = it }
        compose.runOnIdle { assertTrue(model.auth is AuthState.LoggedIn) }

        monitorCallback().onLost(ShadowNetwork.newInstance(41))
        ShadowLooper.idleMainLooper()

        assertTrue("a lost network with no shell mounted went unnoticed", OfflineState.offline)
        ReflectionHelpers.callInstanceMethod<Unit>(model, "onCleared")
        val manager = RuntimeEnvironment.getApplication().getSystemService(ConnectivityManager::class.java)
        assertTrue("a cleared view model left its monitor registered", shadowOf(manager).networkCallbacks.isEmpty())
    }

    /** The sign-in POST goes through KnownOfflineApi, and a signed-out app has no recovery loop to
     *  clear the flag: an offline mark on the sign-in form would refuse every sign-in. */
    @Test fun aLostNetworkOnTheSignInFormDoesNotMarkTheAppOffline() {
        val model = coldStart(networkValidated = true)
        waitFor { model.auth == AuthState.LoggedOut }

        monitorCallback().onLost(ShadowNetwork.newInstance(42))
        ShadowLooper.idleMainLooper()

        assertFalse("the sign-in form was marked offline", OfflineState.offline)
    }

    /**
     * A session that ends WITHOUT wiping the vault never reached `endVaultSession`'s markOnline:
     * here a held snapshot (a session that expired earlier) and no credentials, so the cold start
     * signs out through `clearLocalSession`, which keeps the hold. An offline mark made before that
     * — the monitor during Loading — then stranded the sign-in form, because the sign-in POST goes
     * through KnownOfflineApi and nothing on that screen clears the flag.
     */
    @Test fun aSignOutThatKeepsTheVaultStillOpensTheSignInFormOnline() {
        seedVault()
        vault.hold()
        assertEquals("precondition: the snapshot is held", "user-1", vault.heldUser())
        // What the monitor would have done while the cold start was still Loading.
        OfflineState.markOffline(null)

        val model = coldStart(networkValidated = true)
        waitFor { model.auth == AuthState.LoggedOut }

        assertEquals("the sign-out took the path that keeps the hold", "user-1", vault.heldUser())
        assertFalse("the sign-in form opened offline", OfflineState.offline)
        // The app signs in with OPAQUE and never posts to the legacy auth/login.
        api.onOpaqueSignIn("correct horse", """{"access_token":"a","refresh_token":"r"}""")
        model.login("robert@example.com", "correct horse")
        waitFor { api.requests.contains("POST auth/opaque/login/start") }
    }

    // --- no foreground sweep while offline ------------------------------------------------

    @Test fun theForegroundRefreshStartsNothingWhileTheAppKnowsItIsOffline() {
        seedVault()
        val model = compose.loggedInTestViewModel(repo).also { vm = it }
        OfflineState.markOffline(123L)

        compose.runOnIdle { model.refreshOnForeground(session) }
        // Long enough for a launched sweep or widget refresh to have sent its first request.
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(1_000)
        while (System.nanoTime() < deadline) { ShadowLooper.idleMainLooper(); Thread.sleep(20) }

        assertTrue("an offline foreground started network work: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun theForegroundRefreshSweepsTheVaultWhenOnline() {
        seedVault()
        val model = compose.loggedInTestViewModel(repo).also { vm = it }

        compose.runOnIdle { model.refreshOnForeground(session) }

        waitFor { api.requests.any { it.startsWith("GET families/$FAMILY_ID/") } }
    }

    // --- T156: a cold start behind the lock screen is under the lock --------------------------

    private fun armPinLock() = runBlocking {
        com.dossiermd.data.NativeRefreshFixtures.armPinSession(repo.tokens,
            TokenPair("access", "header.payload.signature"), pin)
        repo.tokens.clearMemory()
    }

    private fun heldDataKey(): Any? = ReflectionHelpers.getField(vault.dataKey, "key")

    private fun lockedColdStart(): MainViewModel {
        seedVault()
        armPinLock()
        // Seeding held the vault data key, as a process that outlived an unlocked session would.
        assertNotNull("precondition: the seed left the data key held", heldDataKey())
        val model = coldStart(networkValidated = true)
        waitFor { model.locked }
        // The forget runs off Main; the seal is already in place.
        waitFor { heldDataKey() == null }
        return model
    }

    private fun assertSealed() {
        assertNotNull("the read still answers under the lock", vault.read("user-1", FAMILY_ID, VaultDatasets.ME))
        assertEquals("a read behind the lock screen cached plaintext", 0, vault.openedCount())
        assertNull("a read behind the lock screen held the vault data key", heldDataKey())
    }

    private fun assertUnsealed() {
        // Confirmed Me is persisted asynchronously, and every write evicts its old cache
        // entry. Hold the write/scope monitor across the read and assertions, so a legitimate
        // profile refresh cannot masquerade as a still-sealed vault. sealOpened stays lock-free.
        synchronized(vault) {
            assertNotNull("the unlocked snapshot disappeared", vault.read("user-1", FAMILY_ID, VaultDatasets.ME))
            assertTrue("the unlock left the vault sealed", vault.openedCount() >= 1)
            assertNotNull("the unlock left the data key unheld", heldDataKey())
        }
    }

    @Test fun aColdStartBehindTheLockSealsTheVaultAndAnOfflineUnlockUnsealsIt() {
        val model = lockedColdStart()
        assertSealed()

        api.stop() // no network: the unlock opens from the vault
        model.unlockWithPin(pin)
        waitFor(20_000) { !model.unlocking && !model.locked && model.auth is AuthState.LoggedIn }

        assertUnsealed()
    }

    @Test fun aColdStartBehindTheLockIsUnsealedByAnOnlineUnlock() {
        api.onMethod("auth/refresh", "POST", """{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}""")
        val model = lockedColdStart()
        assertSealed()

        model.unlockWithPin(pin)
        waitFor(20_000) { !model.unlocking && !model.locked && model.auth is AuthState.LoggedIn }
        assertTrue("the online unlock took the live path: ${api.requests}", api.requests.contains("GET me"))

        assertUnsealed()
    }
}
