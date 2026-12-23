package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.ServerAddressCopy
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.probeServer
import java.io.File
import java.util.concurrent.atomic.AtomicReference
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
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

/**
 * Switching server clears the tokens, the saved copy and the unsent entries before the new address is
 * in use, by both routes (a region, "Your own server"), and an address that fails its check changes
 * nothing. TWIN: iOS SwitchServerTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class SwitchServerTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private val original = ApiEnvironment.current
    private val region = if (original == ApiEnv.PROD_US) ApiEnv.PROD_EU else ApiEnv.PROD_US
    private val ownServer = "https://health.example.org/api/"
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var vm: MainViewModel

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
        vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vm = testViewModel(api.repository(vault))
        compose.waitForSessionCondition { vm.auth == AuthState.LoggedOut }
        // What a previous server left behind.
        runSessionIo {
            vm.repo.tokens.save(TokenPair("old-access", "old-refresh"))
            vault.setActiveScope("user-1", "family-1")
            vault.write("user-1", "family-1", VaultDatasets.MEASUREMENTS, "[]")
            vault.queue("user-1").enqueue(
                OfflineQueue.PendingWrite("key-1-aaaaaaaa", "measurement", "family-1", "measurements", "{}", 1_000L),
            )
        }
        assertEquals(KEPT, left())
    }

    @After fun teardown() {
        try { sessionHarnessCleanup.close() } finally {
            ApiEnvironment.set(original)
            runSessionIo { vm.repo.tokens.setApiServer(original.id, null) }
            api.stop()
        }
    }

    private val queueFile get() = File(tmp.root, "user-1/queue.bin")

    /** What of the previous server is still on the device: files first, they are the quick look. */
    private fun left(): Triple<Boolean, Boolean, Boolean> {
        val snapshot = vault.hasSnapshot("user-1", "family-1", VaultDatasets.MEASUREMENTS)
        val queued = queueFile.exists()
        return Triple(snapshot, queued, runSessionIo { vm.repo.tokens.refreshToken() } != null)
    }

    /** Runs [switch], looking at the files from another thread at the moment [target] becomes the server. */
    private fun assertClearedBeforeUse(target: ApiEnv, switch: () -> Unit) {
        val atSwitch = AtomicReference<Pair<Boolean, Boolean>>()
        val watcher = Thread {
            while (ApiEnvironment.current != target && !Thread.currentThread().isInterrupted) Thread.onSpinWait()
            atSwitch.set(vault.hasSnapshot("user-1", "family-1", VaultDatasets.MEASUREMENTS) to queueFile.exists())
        }.apply { isDaemon = true; start() }
        try {
            compose.runOnIdle(switch)
            compose.waitForSessionCondition { vm.apiEnv == target }
            watcher.join(5_000)
            assertEquals("the saved copy and the queue must go before the switch", false to false, atSwitch.get())
            assertEquals(Triple(false, false, false), left())
        } finally { watcher.interrupt() }
    }

    @Test fun pickingARegionClearsEverythingFirst() {
        assertClearedBeforeUse(region) { vm.switchEnvironment(region) }
        assertNull(ApiEnvironment.customBaseUrl)
    }

    @Test fun connectingToAnOwnServerClearsEverythingFirst() {
        api.on("client-policy", """{"minimum_versions":{}}""")
        var checkedWith: Triple<Boolean, Boolean, Boolean>? = null
        vm.probe = { base ->
            assertEquals(ownServer, base)
            checkedWith = Triple(vault.hasSnapshot("user-1", "family-1", VaultDatasets.MEASUREMENTS), queueFile.exists(),
                runBlocking { vm.repo.tokens.refreshToken() } != null)
            probeServer(api.baseUrl)
        }
        var connected = false
        assertClearedBeforeUse(ApiEnv.CUSTOM) { vm.connectOwnServer("health.example.org") { connected = true } }
        compose.waitForSessionCondition { connected }
        assertEquals("nothing is cleared while the address is only being checked", KEPT, checkedWith)
        assertEquals(ownServer, ApiEnvironment.baseUrl)
    }

    @Test fun anAddressThatFailsItsCheckChangesNothing() {
        // Refused: answers, but not like a DossierMD server. Unreachable: a closed port.
        val refused = { _: String -> probeServer(api.baseUrl) }
        val unreachable = { _: String -> probeServer("https://127.0.0.1:1/api/") }
        api.on("client-policy", """{"detail":"no"}""", statusCode = 403)
        for (check in listOf(refused, unreachable)) {
            vm.probe = check
            compose.runOnIdle { vm.connectOwnServer("health.example.org") { error("must not connect") } }
            compose.waitForSessionCondition { !vm.ownServerChecking && vm.ownServerError != null }
            assertEquals(ServerAddressCopy.errorUnreachable("health.example.org"), vm.ownServerError)
            assertUnchanged()
            compose.runOnIdle { vm.clearOwnServerError() }
        }
        // Not an address at all: never even checked.
        vm.probe = { error("must not check") }
        compose.runOnIdle { vm.connectOwnServer("http://health.example.org") { error("must not connect") } }
        assertTrue(vm.ownServerError != null)
        assertFalse(vm.ownServerChecking)
        assertUnchanged()
    }

    private fun assertUnchanged() {
        assertEquals(original, ApiEnvironment.current)
        assertEquals(original, vm.apiEnv)
        assertEquals(KEPT, left())
    }

    private companion object {
        /** The saved copy, the queue and the tokens are all still there. */
        val KEPT = Triple(true, true, true)
    }
}
