package com.dossiermd.data

import com.dossiermd.BuildConfig
import com.dossiermd.MutableRetryClock
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.ReplayOutcome
import com.dossiermd.data.offline.drainOfflineQueue
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import java.util.concurrent.CopyOnWriteArrayList
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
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
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * ADR-0062 over the PRODUCTION clients ([Network.build]) and a MockWebServer: every request
 * carries the client signal, and DossierMD's 426 `client_upgrade_required` raises
 * [ClientUpgradeState] while costing nothing: no sign-out, no cleared token, no generation bump,
 * no wiped vault, no parked or dropped queue entry.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ClientSignalNetworkTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val clock = MutableRetryClock()
    private val seen = CopyOnWriteArrayList<RecordedRequest>()
    @Volatile private var answer: (RecordedRequest) -> MockResponse = { json(200, "{}") }
    private lateinit var baseUrl: String
    private lateinit var tokens: TokenStore
    private lateinit var clients: Network.Clients
    private lateinit var repo: DossierMDRepository
    private lateinit var repoVault: OfflineVault
    private var wiped = false

    private fun json(code: Int, body: String) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private fun upgrade() = json(
        426,
        """{"detail":{"code":"client_upgrade_required","message":"This version of DossierMD is no longer supported. Update to continue.","minimum_version":"9.0"}}""",
    )

    private fun RecordedRequest.route() = "$method ${path.orEmpty().substringBefore('?')}"

    @Before fun setup() {
        ClientUpgradeState.clear()
        OfflineState.markOnline()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                seen += request
                return answer(request)
            }
        }
        baseUrl = server.url("/").toString()
        val ctx = RuntimeEnvironment.getApplication()
        tokens = TokenStore(ctx, apiBase = { baseUrl })
        clients = Network.build(tokens, baseUrl)
        val vault = OfflineVault(tmp.root, { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
        vault.setActiveScope("user-1", FAMILY)
        repoVault = vault
        repo = DossierMDRepository(clients.service, tokens, HealthConnectManager(ctx), vault = vault, refreshClients = clients)
        runBlocking { tokens.clear(); tokens.save(TokenPair("access", "refresh")) }
        NativeRefreshFixtures.observeRefusal(tokens) { wiped = true }
    }

    @After fun teardown() {
        runBlocking { tokens.clear() }
        clients.api.dispatcher.cancelAll()
        clients.refresh.dispatcher.cancelAll()
        ClientUpgradeState.clear()
        OfflineState.markOnline()
        server.shutdown()
    }

    private fun assertSignal(request: RecordedRequest) {
        val expected = clientSignalHeaders(BuildConfig.VERSION_NAME)
        assertEquals(setOf(CLIENT_KIND_HEADER, CLIENT_VERSION_HEADER, CLIENT_CAPABILITIES_HEADER), expected.keys)
        for ((name, value) in expected) assertEquals("${request.route()} $name", value, request.getHeader(name))
        assertEquals("android", request.getHeader("X-Client"))
        assertEquals(BuildConfig.VERSION_NAME, request.getHeader("X-Client-Version"))
        assertEquals("upgrade_required,vault_key_epoch", request.getHeader("X-Client-Capabilities"))
    }

    private fun reading(key: String) = OfflineQueue.PendingWrite(
        idempotencyKey = key,
        kind = "measurement",
        familyId = FAMILY,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"glucose","value":5.4}""",
        capturedAtEpochMs = 1_792_152_000_000L,
    )

    /** Everything a 426 must leave exactly as it was. */
    private fun assertNothingWasLost(owner: TokenStore.RefreshOwner, generation: Long) {
        assertEquals("the stored credentials changed", owner, tokens.refreshOwner())
        assertEquals("the session generation moved", generation, tokens.sessionOwnerGeneration())
        assertTrue("the session ended", runBlocking { repo.hasSession() })
        assertFalse("the rejection cleanup (vault wipe) ran", wiped)
        assertEquals("the vault scope was dropped", "user-1" to FAMILY, repo.offlineScope())
    }

    @Test fun anAuthenticatedRequestCarriesTheSignal() {
        runCatching { runBlocking { clients.service.me() } }
        val request = seen.single { it.route() == "GET /me" }
        assertEquals("Bearer access", request.getHeader("Authorization"))
        assertSignal(request)
        // The device headers still ride along; the signal did not replace them.
        assertTrue(!request.getHeader("X-Device-Id").isNullOrBlank())
    }

    @Test fun theRefreshCarriesTheSignal() {
        answer = { json(200, """{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}""") }
        tokens.refreshSession(tokens.refreshOwner()!!)
        assertSignal(seen.single { it.route() == "POST /auth/refresh" })
    }

    @Test fun anUnauthenticatedRequestCarriesTheSignalAndThePolicyReadSendsNoBearer() {
        answer = { json(200, """{"minimum_versions":{"web":null,"android":null,"ios":null}}""") }
        runBlocking { clients.service.clientPolicy() }
        val policy = seen.single { it.route() == "GET /client-policy" }
        assertNull("the public policy read must not carry the session", policy.getHeader("Authorization"))
        assertSignal(policy)

        runBlocking { tokens.clear() }
        runCatching { runBlocking { clients.service.vaultEpoch() } }
        val epoch = seen.single { it.route() == "GET /auth/vault-epoch" }
        assertNull(epoch.getHeader("Authorization"))
        assertSignal(epoch)
    }

    @Test fun aThirdPartyClientNeverGetsTheSignal() {
        assertTrue(LibreLinkUpClient.defaultClient().interceptors.none { it is ClientSignalInterceptor })
        assertTrue(clients.api.interceptors.any { it is ClientSignalInterceptor })
        assertTrue(clients.refresh.interceptors.any { it is ClientSignalInterceptor })
        // The event stream opens its own client: it is a request to DossierMD like any other.
        val stream = RealtimeClient(clients.service)
        val streamClient = RealtimeClient::class.java.getDeclaredField("client").apply { isAccessible = true }
            .get(stream) as okhttp3.OkHttpClient
        assertTrue(streamClient.interceptors.any { it is ClientSignalInterceptor })
    }

    @Test fun anUpgradeRequiredAnswerRaisesTheStateAndKeepsTheSessionVaultAndQueue() = runBlocking {
        val owner = tokens.refreshOwner()!!
        val generation = tokens.sessionOwnerGeneration()
        repo.offlineQueue()!!.enqueue(reading("waiting"))
        answer = { upgrade() }

        val error = runCatching { clients.service.me() }.exceptionOrNull()

        assertTrue("expected the upgrade failure, got $error", error is ClientUpgradeRequiredException)
        assertTrue(ClientUpgradeState.required)
        // "Could not ask": a read may fall back to the vault and a write is queued, never refused.
        assertTrue(OfflinePolicy.isUnreachable(error))
        assertFalse(OfflinePolicy.isSessionRejected(error))
        assertFalse(OfflinePolicy.isApiRejection(error))
        assertNothingWasLost(owner, generation)
        val queued = repo.offlineQueue()!!.snapshot().single()
        assertEquals("waiting", queued.idempotencyKey)
        assertTrue(queued.willReplay)
    }

    @Test fun a426ThatIsNotDossierMDsOwnUpgradeAnswerIsAnOrdinaryError() = runBlocking {
        for (response in listOf(
            MockResponse().setResponseCode(426).setHeader("Content-Type", "text/html").setBody("<html>Upgrade Required</html>"),
            // Even with the right words, an appliance's page is not DossierMD's answer.
            MockResponse().setResponseCode(426).setHeader("Content-Type", "text/html")
                .setBody("""{"detail":{"code":"client_upgrade_required"}}"""),
            json(426, """{"detail":"client_upgrade_required"}"""),
            json(426, """{"detail":{"code":"something_else"}}"""),
            json(400, """{"detail":{"code":"client_upgrade_required"}}"""),
        )) {
            answer = { response }
            val error = runCatching { clients.service.me() }.exceptionOrNull()
            assertTrue("expected the plain HTTP error, got $error", error is retrofit2.HttpException)
            assertFalse(ClientUpgradeState.required)
        }
    }

    @Test fun aRefreshAnswered426IsDeferredAndKeepsEverything() {
        val owner = tokens.refreshOwner()!!
        val generation = tokens.sessionOwnerGeneration()
        answer = { upgrade() }

        val result = tokens.refreshSession(owner)

        assertEquals(1, seen.count { it.route() == "POST /auth/refresh" })
        assertEquals(TokenStore.RefreshResult.Unreachable, result)
        assertTrue(ClientUpgradeState.required)
        assertNothingWasLost(owner, generation)
        // The repository reads it as "offline", never as a rejection of the session.
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, runBlocking { repo.refreshAccess() })
        assertNothingWasLost(owner, generation)
    }

    @Test fun anExpiredAccessTokenWhoseRefreshIsAnswered426FailsAsOfflineAndKeepsTheSession() {
        val owner = tokens.refreshOwner()!!
        val generation = tokens.sessionOwnerGeneration()
        answer = { request ->
            if (request.route() == "POST /auth/refresh") upgrade() else json(401, """{"detail":"token expired"}""")
        }

        val error = runCatching { runBlocking { clients.service.me() } }.exceptionOrNull()

        assertTrue("expected an offline failure, got $error", error is java.io.IOException)
        assertTrue(OfflinePolicy.isUnreachable(error))
        assertFalse(OfflinePolicy.isSessionRejected(error))
        assertTrue(ClientUpgradeState.required)
        assertNothingWasLost(owner, generation)
    }

    /** The drain over the production client: a replayed write answered 426 stops the drain with
     *  EVERY entry live, exactly as the restore 503 and the vault-key 428 do. Nothing is parked as
     *  "Needs review", nothing is counted against an entry, nothing is reported as refused. */
    @Test fun aReplayAnswered426KeepsEveryQueuedEntryLive() = runBlocking {
        val owner = tokens.refreshOwner()!!
        val generation = tokens.sessionOwnerGeneration()
        val queue = repo.offlineQueue()!!
        queue.enqueue(reading("upgrade-a"))
        queue.enqueue(reading("upgrade-b"))
        answer = { upgrade() }
        var refused = 0

        val outcome = drainOfflineQueue(repo) { refused += it }

        val posts = seen.filter { it.method == "POST" && it.path.orEmpty().endsWith("/measurements") }
        assertEquals("the first 426 stops the drain", listOf("upgrade-a"), posts.map { it.getHeader("Idempotency-Key") })
        assertSignal(posts.single())
        assertEquals(ReplayOutcome.RETRY_LATER, outcome)
        assertEquals("nothing is reported as refused", 0, refused)
        val left = queue.snapshot()
        assertEquals(listOf("upgrade-a", "upgrade-b"), left.map { it.idempotencyKey })
        assertTrue("parks nothing, strikes nothing",
            left.all { it.willReplay && it.serverFailures == 0 && it.failureStatus == null })
        assertTrue(ClientUpgradeState.required)
        assertNothingWasLost(owner, generation)

        // The server accepts this build again: the next drain sends both, in order.
        answer = { request -> json(201, """{"id":"row-${request.getHeader("Idempotency-Key")}"}""") }
        assertEquals(ReplayOutcome.DONE, drainOfflineQueue(repo) { refused += it })
        assertEquals(0, refused)
        assertTrue(queue.snapshot().isEmpty())
    }

    @Test fun theStartCheckReadsTheFloorAndAnyFailureIsNoAnswer() = runBlocking {
        fun floors(android: String) = """{"minimum_versions":{"web":null,"android":$android,"ios":"999.0"}}"""
        val cases = listOf(
            json(200, floors("\"999.0\"")) to true,
            json(200, floors("\"0.0.1\"")) to false,
            json(200, floors("null")) to false,
            // Lenient: a floor that is not a readable version string is no floor.
            json(200, floors("999")) to false,
            json(200, floors("\"soon\"")) to false,
            json(200, "{}") to false,
            // Any failure is "could not tell": an older server's 404, a 5xx, a body that is not the policy.
            json(404, """{"detail":"Not Found"}""") to null,
            json(503, """{"detail":"down"}""") to null,
            json(200, "[]") to null,
            MockResponse().setResponseCode(200).setHeader("Content-Type", "text/html").setBody("<html>portal</html>") to null,
        )
        val owner = tokens.refreshOwner()!!
        val generation = tokens.sessionOwnerGeneration()
        for ((response, expected) in cases) {
            answer = { response }
            assertEquals(response.getBody()?.clone()?.readUtf8(), expected, repo.checkClientPolicy())
        }
        // The read itself decides nothing and touches nothing; its caller raises the state.
        assertFalse(ClientUpgradeState.required)
        assertTrue(seen.all { it.route() == "GET /client-policy" && it.getHeader("Authorization") == null })
        assertNothingWasLost(owner, generation)
    }

    /** While the offline copy is viewed behind "Update required",
     *  nothing leaves the device but the public policy re-check. Reads, a refresh, a replay drain
     *  and a capture's own send are all refused before the wire, as "could not ask": the session,
     *  the vault and every queued entry stay, and a capture is still queued on the device. */
    @Test fun viewingTheOfflineCopySendsNothingButThePolicyCheck() = runBlocking {
        val owner = tokens.refreshOwner()!!
        val generation = tokens.sessionOwnerGeneration()
        val queue = repo.offlineQueue()!!
        queue.enqueue(reading("waiting"))
        answer = { json(200, """{"minimum_versions":{"web":null,"android":"999.0","ios":null}}""") }
        ClientUpgradeState.viewOffline()
        assertFalse("nothing to view offline until an update is required", ClientUpgradeState.viewingOffline)
        ClientUpgradeState.raise()
        ClientUpgradeState.viewOffline()
        OfflineState.markOffline(null)

        val read = runCatching { clients.service.me() }.exceptionOrNull()
        assertTrue("expected the local refusal, got $read", read is ClientUpgradeRequiredException)
        assertTrue(OfflinePolicy.isUnreachable(read))
        assertEquals(TokenStore.RefreshResult.Unreachable, tokens.refreshSession(owner))
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, repo.refreshAccess())
        var refused = 0
        assertEquals(ReplayOutcome.RETRY_LATER, drainOfflineQueue(repo) { refused += it })
        assertEquals(0, refused)

        // A quick-log is captured on the device exactly as in ordinary offline mode.
        val outcome = repo.logMeasurement(
            FAMILY,
            MeasurementCreate(member_id = "mem-1", metric_type = "weight", value = 71.2, unit = "kg", measured_at = "2026-09-23T08:00:00Z"),
            confirmOffline = false,
        )
        assertTrue("the capture was not kept: $outcome", outcome == QuickLogOutcome.SAVED_OFFLINE || outcome == QuickLogOutcome.CAPTURED)
        queue.sendMutex.lock(); queue.sendMutex.unlock() // any sender the capture started has finished
        val queued = queue.snapshot()
        assertEquals(listOf("waiting", "measurement"), listOf(queued[0].idempotencyKey, queued[1].kind))
        assertTrue(queued.all { it.willReplay && it.failureStatus == null && it.serverFailures == 0 })

        assertTrue("a request reached the server: ${seen.map { it.route() }}", seen.isEmpty())
        assertNothingWasLost(owner, generation)

        // The one call the mode still makes: public, no bearer, and it changes nothing by itself.
        assertEquals(true, repo.checkClientPolicy())
        assertEquals(listOf("GET /client-policy"), seen.map { it.route() })
        assertNull(seen.single().getHeader("Authorization"))
        assertTrue(ClientUpgradeState.viewingOffline)

        // Leaving the mode ("Update") lets requests out again; a clear resets both flags.
        ClientUpgradeState.leaveOffline()
        assertTrue(ClientUpgradeState.required)
        runCatching { clients.service.me() }
        // (The refresh attempted above is still pending, so the first request out may be its POST.)
        assertTrue("still nothing leaves: ${seen.map { it.route() }}", seen.any { it.route() != "GET /client-policy" })
        ClientUpgradeState.viewOffline()
        ClientUpgradeState.clear()
        assertFalse(ClientUpgradeState.required)
        assertFalse(ClientUpgradeState.viewingOffline)
    }

    /** "Something to view" = a session on this device AND its saved `me` snapshot. */
    @Test fun theOfflineCopyIsOfferedOnlyForASessionWithASavedCopy() = runBlocking {
        assertFalse("signed in, nothing saved", repo.canViewOfflineCopy())
        repoVault.write("user-1", FAMILY, com.dossiermd.data.offline.VaultDatasets.ME, "{}")
        assertTrue("signed in with a saved copy", repo.canViewOfflineCopy())

        // App-locked: the sealed session still counts (the lock screen comes first, as always).
        NativeRefreshFixtures.armPinSession(tokens)
        tokens.clearMemory()
        assertTrue(tokens.credentialState() is CredentialLoadState.Locked)
        assertTrue("locked with a saved copy", repo.canViewOfflineCopy())
        assertTrue("asking must not unlock anything", tokens.credentialState() is CredentialLoadState.Locked)

        // Signed out: never, whatever is on disk.
        tokens.clear()
        assertFalse("signed out", repo.canViewOfflineCopy())
        assertTrue(seen.isEmpty())
    }

    private companion object {
        const val FAMILY = "fam-1"
    }
}
