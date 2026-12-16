package com.dossiermd.data

import com.dossiermd.health.HealthConnectManager
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.FIXTURE_ISSUER_SEED
import com.dossiermd.ui.fixtureGrantEpoch
import com.dossiermd.ui.signInKeyFailure
import com.google.gson.Gson
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * ADR-0062 unknown-mode safety: `auth/vault-epoch` names the server's `tno_mode`. "compat" and
 * "enforce" behave as before; any other value (a mode this build has never heard of, blank, or
 * missing) stops the sign-in ceremony before a credential is sent, with
 * [SERVER_NEEDS_NEWER_APP], and raises "Update required". It never guesses a mode.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ServerModeGateTest {
    private val app get() = RuntimeEnvironment.getApplication()
    private val server = MockWebServer()
    private val routes = CopyOnWriteArrayList<String>()
    @Volatile private var epochBody = "{}"
    private lateinit var baseUrl: String
    private lateinit var tokens: TokenStore
    private lateinit var clients: Network.Clients
    private lateinit var repo: DossierMDRepository

    @Before fun setup() {
        ClientUpgradeState.clear()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val route = "${request.method} ${request.path.orEmpty().substringBefore('?')}"
                routes += route
                return if (route == "GET /auth/vault-epoch") {
                    MockResponse().setHeader("Content-Type", "application/json").setBody(epochBody)
                } else {
                    MockResponse().setResponseCode(404).setHeader("Content-Type", "application/json")
                        .setBody("""{"detail":"not found"}""")
                }
            }
        }
        baseUrl = server.url("/").toString()
        tokens = TokenStore(app, apiBase = { baseUrl })
        clients = Network.build(tokens, baseUrl)
        repo = DossierMDRepository(
            initialApi = clients.service,
            tokens = tokens,
            health = HealthConnectManager(app),
            appContext = app,
            refreshClients = clients,
        )
        // The server's issuer key is confirmed, as a person would on the sign-in form.
        VaultCustody.confirmServerKeyPin(
            baseUrl,
            TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(FIXTURE_ISSUER_SEED)),
            null,
            app,
        )
    }

    @After fun teardown() {
        runBlocking { tokens.clear() }
        clients.api.dispatcher.cancelAll()
        clients.refresh.dispatcher.cancelAll()
        VaultCustody.clearAll(app)
        VaultCustody.resetPinsForTest(app)
        ClientUpgradeState.clear()
        server.shutdown()
    }

    /** A verified epoch with [mode] as its `tno_mode`; null leaves the field out. */
    private fun epoch(mode: Any?): String =
        Gson().toJson(mapOf("epoch" to fixtureGrantEpoch()) + (mode?.let { mapOf("tno_mode" to it) } ?: emptyMap()))

    @Test fun theKnownModesPassExactlyAsBefore() {
        for (mode in listOf("compat", "enforce")) {
            epochBody = epoch(mode)
            val check = runBlocking { repo.checkServerPin() }
            assertTrue("$mode: $check", check is VaultCustody.ServerPinCheckResult.Verified)
            assertFalse(mode, ClientUpgradeState.required)
        }
    }

    @Test fun anUnknownBlankOrMissingModeRefusesTheCeremonyAndRaisesUpdateRequired() {
        for (mode in listOf<Any?>("strict", "ENFORCE", "", 1, null)) {
            ClientUpgradeState.clear()
            routes.clear()
            epochBody = epoch(mode)

            val refusal = runCatching { runBlocking { repo.checkServerPin() } }.exceptionOrNull()

            assertTrue("mode=$mode: expected a refusal, got $refusal", refusal is ServerNeedsNewerAppException)
            assertEquals(SERVER_NEEDS_NEWER_APP, refusal?.message)
            assertTrue("mode=$mode", ClientUpgradeState.required)
            // Only the public epoch read went out: no OPAQUE step, no credential.
            assertEquals(listOf("GET /auth/vault-epoch"), routes.toList())
        }
    }

    @Test fun theRefusalReachesEverySignInFormAsItsOwnSentence() {
        // The second step restarts from the password form with the refusal's own message.
        val failure = signInKeyFailure(ServerNeedsNewerAppException())
        assertEquals(SERVER_NEEDS_NEWER_APP, failure?.message)
        assertEquals(true, failure?.restart)
        // It is a server-key refusal by type, so every ceremony that refuses those refuses this.
        assertTrue((ServerNeedsNewerAppException() as Throwable) is VaultCustody.ServerKeyUnverifiedException)
    }

    @Test fun theModeGateItselfIsPure() {
        requireKnownTnoMode("compat")
        requireKnownTnoMode("enforce")
        assertFalse(ClientUpgradeState.required)
        assertTrue(runCatching { requireKnownTnoMode(null) }.exceptionOrNull() is ServerNeedsNewerAppException)
        assertTrue(ClientUpgradeState.required)
    }
}
