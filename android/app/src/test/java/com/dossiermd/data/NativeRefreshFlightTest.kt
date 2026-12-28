package com.dossiermd.data

import com.dossiermd.data.offline.*
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.runSessionIo
import com.dossiermd.ui.stopSessionWorkers
import com.google.gson.Gson
import java.io.File
import javax.crypto.spec.SecretKeySpec
import javax.crypto.SecretKey
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.Dispatcher
import org.junit.*
import org.junit.Assert.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

// TWIN: ios/DossierMDTests/NativeRefreshFlightTests.swift.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class NativeRefreshFlightTest {
    @get:Rule val tmp = TemporaryFolder()
    private val context = RuntimeEnvironment.getApplication()
    private val clock = ManualDeadlineScheduler()
    private val posts = AtomicInteger()
    private var retryNow = 1_000.0
    private var failCredentialWrite = false
    private var joined = CountDownLatch(3)
    private val arrived = CountDownLatch(1)
    private val release = CountDownLatch(1)
    private val server = MockWebServer()
    private lateinit var tokens: TokenStore
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault
    private var key: SecretKey? = SecretKeySpec(ByteArray(32) { 9 }, "AES")
    private var keyDeletes = 0
    private val bodies = java.util.concurrent.CopyOnWriteArrayList<NativeRefreshRequest>()
    private val replayBearers = java.util.concurrent.CopyOnWriteArrayList<String>()
    private val replayKeys = java.util.concurrent.CopyOnWriteArrayList<String>()
    private val captureKey = "queued-native-aaaaaaaa"

    @Before fun setup() = runBlocking {
        com.dossiermd.ui.OfflineState.markOnline()
        server.start()
        val base = server.url("/").toString()
        tokens = TokenStore(context, requestIdFactory = { NativeRefreshFixtures.RID },
            apiBase = { base }, deadlineScheduler = clock, retryClock = { retryNow },
            beforeCredentialWrite = { if (failCredentialWrite) throw java.io.IOException("fixture write failure") })
        tokens.clear()
        tokens.save(NativeRefreshFixtures.pair())
        tokens.onRefreshJoined = { joined.countDown() }
        val clients = Network.build(tokens, base)
        vault = OfflineVault(tmp.root) { requireNotNull(key) }
        vault.setActiveScope("user-1", "family-1")
        vault.write("user-1", "family-1", "members", "[]")
        repo = DossierMDRepository(clients.service, tokens, HealthConnectManager(context), vault = vault,
            deleteVaultKey = { keyDeletes++; key = null }, refreshClients = clients)
        requireNotNull(repo.offlineQueue()).enqueue(OfflineQueue.PendingWrite(
            captureKey, "measurement", "family-1", "measurements", "{}", requireNotNull(repo.offlineQueue()).retryClock.wallMs()))
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.path == "/auth/refresh") {
                    val body = Gson().fromJson(request.body.readUtf8(), NativeRefreshRequest::class.java)
                    bodies.add(body)
                    posts.incrementAndGet()
                    val restarted = TokenStore(context, apiBase = { base })
                    runBlocking { restarted.loadCredentials() }
                    check(restarted.pendingRefreshRequestId() == body.request_id)
                    arrived.countDown()
                    check(release.await(10, TimeUnit.SECONDS))
                    return json(200, Gson().toJson(NativeRefreshFixtures.pair(generation = 8)))
                }
                val bearer = request.getHeader("Authorization")
                if (request.path == "/families/family-1/measurements") {
                    replayBearers.add(bearer.orEmpty())
                    replayKeys.add(request.getHeader("Idempotency-Key").orEmpty())
                }
                if (bearer != "Bearer fixture-access-1") return json(401, "{\"detail\":\"expired\"}")
                return when (request.path) {
                    "/me" -> json(200, "{\"id\":\"user-1\",\"email\":\"a@example.test\",\"display_name\":\"T\",\"units\":[{\"id\":\"family-1\",\"name\":\"F\"}]}")
                    "/families/family-1/measurements" -> json(201, "{\"id\":\"saved-1\",\"idempotent_replay\":false}")
                    "/families/family-1/assistant/chat/stream" -> json(200, "data: {}\n\n")
                    else -> json(503, "{}") // bounded post-drain reload; no extra refresh
                }
            }
        }
    }
    private fun json(status: Int, body: String) = MockResponse().setResponseCode(status)
        .setHeader("Content-Type", "application/json").setBody(body)

    @After fun cleanup() {
        release.countDown()
        try {
            if (::tokens.isInitialized) tokens.onRefreshJoined = {}
            runSessionIo {
                if (::repo.isInitialized) stopSessionWorkers(repo)
                if (::tokens.isInitialized) tokens.clear()
            }
        } finally {
            server.shutdown()
            com.dossiermd.ui.OfflineState.markOnline()
        }
    }

    @Test fun unlockForegroundAndReplayShareOneFlight() = runBlocking {
        val explicit = async(Dispatchers.IO) { repo.refreshAccess() }
        try {
            assertTrue(arrived.await(10, TimeUnit.SECONDS))
            val foreground = async(Dispatchers.IO) { repo.rawApi.me() }
            val replay = async(Dispatchers.IO) { drainOfflineQueue(repo, onRefused = {}) }
            assertTrue(joined.await(10, TimeUnit.SECONDS))
            assertFalse(explicit.isCompleted)
            assertFalse(foreground.isCompleted)
            assertFalse(replay.isCompleted)
            assertEquals(1, posts.get())
            assertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            release.countDown()
            assertEquals(DossierMDRepository.RefreshOutcome.OK, explicit.await())
            assertEquals("user-1", foreground.await().id)
            replay.await()
            assertEquals(1, posts.get())
            assertTrue(bodies.single().request_id == NativeRefreshFixtures.RID)
            assertEquals(8L, tokens.refreshOwner()?.refreshGeneration)
            assertNull(tokens.pendingRefreshRequestId())
            assertTrue(replayBearers.isNotEmpty())
            assertTrue(replayBearers.all { it == "Bearer fixture-access-1" })
            assertTrue(replayKeys.all { it == captureKey })
            assertFalse(requireNotNull(repo.offlineQueue()).snapshot().any { it.willReplay })
        } finally { release.countDown() }
    }

    // TWIN: NativeRefreshFlightTests. These direct transports must share AuthInterceptor's
    // preflight even while the predecessor access token is still usable.
    @Test fun directReplayWaitsForPendingRefresh() = pendingDirectRequest(false)
    @Test fun directStreamWaitsForPendingRefresh() = pendingDirectRequest(true)
    @Test fun supersededDirectReplaySendsNothing() = supersededDirectRequest(false)
    @Test fun supersededDirectStreamSendsNothing() = supersededDirectRequest(true)

    private suspend fun directRequest(stream: Boolean) {
        if (stream) repo.rawApi.assistantChatStream("family-1", AssistantChatRequest(question = "Fixture")).close()
        else {
            val response = repo.rawApi.replayQuickLog("family-1", "measurements", captureKey,
                "{}".toRequestBody("application/json".toMediaType()))
            response.body()?.close()
            assertEquals(201, response.code())
        }
    }

    private fun pendingDirectRequest(stream: Boolean) = runSessionIo {
        val owner = requireNotNull(tokens.refreshOwner())
        assertNotNull(tokens.prepareRefresh(owner))
        val request = async(Dispatchers.IO) { directRequest(stream) }
        try {
            assertTrue(arrived.await(5, TimeUnit.SECONDS))
            assertEquals(1, server.requestCount) // Only refresh; the resource has not been sent.
            assertFalse(request.isCompleted)
            assertEquals(owner, tokens.refreshOwner())
            release.countDown()
            request.await()
            assertEquals(2, server.requestCount)
            assertEquals("/auth/refresh", requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)).path)
            val sent = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS))
            assertEquals(if (stream) "/families/family-1/assistant/chat/stream" else "/families/family-1/measurements", sent.path)
            assertEquals("Bearer fixture-access-1", sent.getHeader("Authorization"))
            if (!stream) assertEquals(captureKey, sent.getHeader("Idempotency-Key"))
            assertEquals(8L, tokens.refreshOwner()?.refreshGeneration)
            assertNull(tokens.pendingRefreshRequestId())
        } finally { release.countDown() }
    }

    private fun supersededDirectRequest(stream: Boolean) = runSessionIo {
        val owner = requireNotNull(tokens.refreshOwner())
        assertNotNull(tokens.prepareRefresh(owner))
        assertTrue(tokens.markRefreshSuperseded(owner))
        val predecessor = NativeRefreshFixtures.credentialBytes(tokens)
        val failure = runCatching { directRequest(stream) }.exceptionOrNull()
        assertTrue(OfflinePolicy.isUnreachable(failure))
        assertEquals(0, server.requestCount)
        assertEquals(owner, tokens.refreshOwner())
        assertTrue(tokens.requiresRefreshSignIn())
        assertEquals(NativeRefreshFixtures.RID, tokens.pendingRefreshRequestId())
        assertTrue(predecessor.contentEquals(NativeRefreshFixtures.credentialBytes(tokens)))
        assertEquals(1, requireNotNull(repo.offlineQueue()).snapshot().count { it.willReplay })
        assertEquals(0, keyDeletes)
    }

    @Test fun fourSecondWaiterLeavesButWorkerCanPublish() = runBlocking { deadlineCase(true) }
    @Test fun twentySecondCeilingPreservesPendingAndQueue() = runBlocking { deadlineCase(false) }

    // TWIN: NativeRefreshFlightTests logout regressions. Revocation needs access, not refresh.
    @Test fun pendingLogoutUsesAccessWithoutRefresh() = runBlocking { logoutWithoutRefresh(false, 204) }
    @Test fun supersededLogoutUsesAccessWithoutRefresh() = runBlocking { logoutWithoutRefresh(true, 204) }
    @Test fun refusedLogoutDoesNotRefreshOrReplay() = runBlocking { logoutWithoutRefresh(false, 401) }

    // TWIN: NativeRefreshFlightTests + OfflinePolicyTests' original direct-clear regression.
    @Test fun directClearWipesVaultWithoutViewModel() = runBlocking { directClear(false) }
    @Test fun directClearWipesVaultWithoutCredentials() = runBlocking { directClear(true) }

    private suspend fun directClear(absent: Boolean) {
        if (absent) tokens.clear()
        tokens.clearBlocking()
        assertTrue(tokens.isCurrentRejection())
        assertNull(tokens.refreshOwner())
        assertNull(vault.activeScope())
        assertFalse(File(tmp.root, "user-1/queue.bin").exists())
        assertEquals(1, keyDeletes)
    }

    private suspend fun logoutWithoutRefresh(superseded: Boolean, status: Int) {
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.prepareRefresh(owner)
        if (superseded) assertTrue(tokens.markRefreshSuperseded(owner))
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) =
                if (request.path == "/auth/logout") json(status, if (status == 204) "" else "{}")
                else json(503, "{\"detail\":{\"code\":\"security_store_unavailable\"}}")
        }
        val result = runCatching { repo.rawApi.logout() }
        if (status == 204) assertTrue(result.isSuccess)
        else assertEquals(401, (result.exceptionOrNull() as? retrofit2.HttpException)?.code())
        assertEquals(1, server.requestCount)
        val sent = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS))
        assertEquals("/auth/logout", sent.path)
        assertEquals("Bearer fixture-access-0", sent.getHeader("Authorization"))
        assertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        assertEquals(superseded, tokens.requiresRefreshSignIn())
        assertEquals(0, keyDeletes)
    }

    private suspend fun deadlineCase(succeed: Boolean) = coroutineScope {
        joined = CountDownLatch(2)
        val owner = requireNotNull(tokens.refreshOwner())
        val short = async(Dispatchers.IO) { repo.refreshAccess() }
        val long = async(Dispatchers.IO) { tokens.refreshSession(owner) }
        try {
            assertTrue(arrived.await(10, TimeUnit.SECONDS))
            assertTrue(joined.await(10, TimeUnit.SECONDS))
            clock.awaitScheduled(4_000)
            clock.awaitScheduled(20_000)
            clock.advanceTo(3_999)
            assertFalse(short.isCompleted)
            clock.advanceTo(4_000)
            assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, short.await())
            assertFalse(long.isCompleted)
            assertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            if (succeed) {
                clock.advanceTo(10_000)
                release.countDown()
                assertTrue(long.await() is TokenStore.RefreshResult.Refreshed)
                assertEquals(8L, tokens.refreshOwner()?.refreshGeneration)
                assertNull(tokens.pendingRefreshRequestId())
            } else {
                clock.advanceTo(19_999)
                assertFalse(long.isCompleted)
                clock.advanceTo(20_000)
                assertEquals(TokenStore.RefreshResult.Unreachable, long.await())
                val restarted = TokenStore(context, apiBase = { server.url("/").toString() })
                restarted.loadCredentials()
                assertEquals(7L, restarted.refreshOwner()?.refreshGeneration)
                assertTrue(restarted.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            }
            assertEquals(1, posts.get())
            assertEquals(1, requireNotNull(repo.offlineQueue()).snapshot().count { it.willReplay })
            assertEquals(0, keyDeletes)
        } finally { release.countDown() }
    }

    // TWIN: NativeRefreshFlightTests.testWorkerDeadlineIncludesRefusalCleanup.
    @Test fun workerDeadlineIncludesRefusalCleanup() = runBlocking {
        joined = CountDownLatch(2)
        val cleaning = CountDownLatch(1)
        val finishCleanup = CountDownLatch(1)
        val finalized = CountDownLatch(1)
        val factory = requireNotNull(tokens.rejectionCleanupFactory)
        tokens.rejectionCleanupFactory = { reservation, refusal ->
            val cleanup = factory(reservation, refusal)
            val action: () -> Boolean = {
                cleaning.countDown()
                check(finishCleanup.await(10, TimeUnit.SECONDS))
                cleanup()
            }
            action
        }
        val finalization = tokens.onReservedSessionFinalized
        tokens.onReservedSessionFinalized = { finalization(); finalized.countDown() }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                arrived.countDown()
                check(release.await(10, TimeUnit.SECONDS))
                return json(401, "{\"detail\":{\"code\":\"refresh_expired\"}}")
            }
        }
        val owner = requireNotNull(tokens.refreshOwner())
        val short = async(Dispatchers.IO) { repo.refreshAccess() }
        val long = async(Dispatchers.IO) { tokens.refreshSession(owner) }
        try {
            assertTrue(arrived.await(5, TimeUnit.SECONDS))
            assertTrue(joined.await(5, TimeUnit.SECONDS))
            clock.awaitScheduled(4_000); clock.awaitScheduled(20_000)
            release.countDown()
            assertTrue(cleaning.await(5, TimeUnit.SECONDS))
            clock.advanceTo(4_000)
            assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, withTimeout(5_000) { short.await() })
            clock.advanceTo(19_999)
            assertFalse(long.isCompleted)
            clock.advanceTo(20_000)
            assertEquals(TokenStore.RefreshResult.Unreachable, withTimeout(5_000) { long.await() })
            assertEquals(1L, finishCleanup.count) // the deadline did not depend on cleanup unblocking
            assertTrue(File(tmp.root, "user-1/queue.bin").exists())
        } finally { release.countDown(); finishCleanup.countDown() }
        assertTrue(finalized.await(5, TimeUnit.SECONDS))
        assertEquals("user-1", vault.heldUser()) // genuine expiry still uses the unchanged hold policy
        assertEquals(0, keyDeletes)
    }

    @Test fun failedRetentionDoesNotClearAuthDataOrKey() = runBlocking {
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.prepareRefresh(owner)
        assertTrue(tokens.markRefreshSuperseded(requireNotNull(tokens.refreshOwner())))
        val queueFile = File(tmp.root, "user-1/queue.bin")
        val keyFile = File(tmp.root, "vault.key")
        val snapshot = File(tmp.root, "user-1/family-1/members.bin").readBytes()
        val ciphertext = queueFile.readBytes()
        val wrappedKey = keyFile.readBytes()
        val credentials = NativeRefreshFixtures.credentialBytes(tokens)
        val active = File(tmp.root, "active.json").readBytes()
        val queue = requireNotNull(repo.offlineQueue())
        vault.beforeRetentionMarkerWrite = { throw java.io.IOException("fixture marker failure") }
        assertTrue(runCatching { repo.beginReauthentication() }.isFailure)
        assertTrue(File(tmp.root, "user-1/family-1/members.bin").readBytes().contentEquals(snapshot))
        assertTrue(queueFile.readBytes().contentEquals(ciphertext))
        assertTrue(keyFile.readBytes().contentEquals(wrappedKey))
        assertTrue(NativeRefreshFixtures.credentialBytes(tokens).contentEquals(credentials))
        assertTrue(File(tmp.root, "active.json").readBytes().contentEquals(active))
        assertEquals(0, keyDeletes)
        assertNotNull(key)
        assertEquals(1, queue.snapshot().size) // original queue was not invalidated
        val restarted = TokenStore(context, apiBase = { server.url("/").toString() })
        assertTrue(restarted.loadCredentials() is CredentialLoadState.Present)
        assertTrue(restarted.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        assertTrue(restarted.requiresRefreshSignIn())
        val reopened = OfflineVault(tmp.root) { requireNotNull(key) }
        assertEquals(captureKey, reopened.queue("user-1").snapshot().single().idempotencyKey)
        assertEquals(0, posts.get())
        assertEquals(0, server.requestCount)
    }

    @Test fun supersededSurvivesRestartWithoutAnotherPost() = runBlocking {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = json(409, "{\"detail\":{\"code\":\"refresh_superseded\"}}")
        }
        assertEquals(DossierMDRepository.RefreshOutcome.SIGN_IN_REQUIRED, repo.refreshAccess())
        assertTrue(tokens.requiresRefreshSignIn())
        val restarted = TokenStore(context, apiBase = { server.url("/").toString() })
        restarted.loadCredentials()
        val clients = Network.build(restarted, server.url("/").toString())
        assertEquals(TokenStore.RefreshResult.SignInRequired, restarted.refreshSession(requireNotNull(restarted.refreshOwner())))
        assertEquals(1, server.requestCount)
        assertNull(vault.heldUser())
        assertEquals(1, requireNotNull(repo.offlineQueue()).snapshot().count { it.willReplay })
        assertEquals(0, keyDeletes)
    }

    @Test fun nonTerminalAndMalformedRepliesKeepPendingQueueAndKey() = runBlocking {
        val cases = listOf(
            Triple(429, "application/json", "{\"detail\":{\"code\":\"refresh_retry_limit\"}}"),
            Triple(503, "application/json", "{\"detail\":{\"code\":\"security_store_unavailable\"}}"),
            Triple(401, "text/html", "proxy"), Triple(403, "text/html", "proxy"),
            Triple(200, "application/json", "{}"),
            Triple(200, "application/json", "{\"access_token\":\"\",\"refresh_token\":\"\"}"),
            Triple(200, "application/json", "{\"access_token\":\"a\",\"refresh_token\":\"r\",\"session_id\":\"partial\"}"),
            Triple(200, "text/html", "<html>portal</html>"))
        for ((status, type, body) in cases) {
            tokens.save(NativeRefreshFixtures.pair())
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest) = json(status, body).setHeader("Content-Type", type)
            }
            assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, repo.refreshAccess())
            assertEquals(7L, tokens.refreshOwner()?.refreshGeneration)
            assertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            assertNull(vault.heldUser())
            assertEquals(1, requireNotNull(repo.offlineQueue()).snapshot().count { it.willReplay })
            assertEquals(0, keyDeletes)
        }
    }

    @Test fun retentionActiveMarkerRemovalFailureKeepsAuthAndCiphertext() = runBlocking {
        tokens.markRefreshSuperseded(requireNotNull(tokens.refreshOwner()))
        val auth = NativeRefreshFixtures.credentialBytes(tokens)
        val queue = requireNotNull(repo.offlineQueue())
        val ciphertext = File(tmp.root, "user-1/queue.bin").readBytes()
        vault.beforeRetentionActiveRemoval = { throw java.io.IOException("fixture pointer failure") }
        assertTrue(runCatching { repo.beginReauthentication() }.isFailure)
        assertTrue(NativeRefreshFixtures.credentialBytes(tokens).contentEquals(auth))
        assertTrue(File(tmp.root, "user-1/queue.bin").readBytes().contentEquals(ciphertext))
        assertEquals(1, queue.snapshot().size)
        assertEquals(0, keyDeletes)
        assertNotNull(vault.activeScope())
        assertEquals("user-1", vault.heldUser())
        vault.beforeRetentionActiveRemoval = {}
        assertTrue(repo.beginReauthentication())
        assertNull(tokens.refreshOwner())
        assertNull(vault.activeScope())
        assertEquals(DossierMDRepository.HeldVault.RESUMED, repo.reconcileHeldVault("user-1"))
        assertEquals(captureKey, requireNotNull(repo.offlineQueue()).snapshot().single().idempotencyKey)
    }

    private fun installedPublication() =
        org.robolectric.util.ReflectionHelpers.getField<VaultRefreshGuard>(repo, "vaultPublication")

    @Test fun aBackgroundWriteDuringRetentionCannotRefuseReauthentication() = runBlocking {
        tokens.markRefreshSuperseded(requireNotNull(tokens.refreshOwner()))
        val publication = installedPublication()
        val entered = CountDownLatch(1)
        lateinit var late: Thread
        vault.beforeRetentionActiveRemoval = {
            late = kotlin.concurrent.thread {
                publication.publish { entered.countDown(); vault.setActiveScope("user-1", "family-1") }
            }
            // Time for the write to get past the guard, if the guard lets it.
            entered.await(1, TimeUnit.SECONDS)
        }
        val retained = repo.beginReauthentication()
        late.join(30_000)
        assertFalse(late.isAlive)
        assertTrue(retained)
        assertNull(tokens.refreshOwner())
        assertNull(vault.activeScope())
        assertEquals("user-1", vault.heldUser())
        assertTrue(installedPublication().active)
    }

    @Test fun reauthenticationOvertakenByANewLoginLeavesAWorkingGuard() = runBlocking {
        tokens.markRefreshSuperseded(requireNotNull(tokens.refreshOwner()))
        vault.beforeRetentionActiveRemoval = {
            runBlocking { tokens.save(NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID)) }
        }
        assertFalse(repo.beginReauthentication())
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        assertTrue(installedPublication().active)
    }

    @Test fun retentionScopeChangedDoesNothing() = runBlocking {
        val stamp = vault.scopeStamp()
        vault.setActiveScope("user-2", "family-2")
        assertFalse(vault.retainForReauthentication(stamp))
        assertEquals("user-2" to "family-2", vault.activeScope())
        assertNull(vault.heldUser())
        assertNotNull(tokens.refreshOwner())
    }

    @Test fun explicitSignInKeepsQueueForSameUserOnly() = runBlocking {
        tokens.markRefreshSuperseded(requireNotNull(tokens.refreshOwner()))
        assertTrue(repo.beginReauthentication())
        assertNull(tokens.refreshOwner())
        assertEquals(0, keyDeletes)
        assertEquals(DossierMDRepository.HeldVault.DISCARDED, repo.reconcileHeldVault("user-2"))
        assertFalse(File(tmp.root, "user-1/queue.bin").exists())
        assertEquals(1, keyDeletes)
    }

    @Test fun restartAfterManualHoldBeforeClearKeepsClaim() = runBlocking {
        tokens.markRefreshSuperseded(requireNotNull(tokens.refreshOwner()))
        assertTrue(vault.retainForReauthentication(vault.scopeStamp()))
        val restarted = TokenStore(context, apiBase = { server.url("/").toString() })
        restarted.loadCredentials()
        assertTrue(restarted.requiresRefreshSignIn())
        assertTrue(repo.beginReauthentication())
        assertEquals("user-1", vault.heldUser())
        assertEquals(0, server.requestCount)
        assertEquals(0, keyDeletes)
    }

    @Test fun lostResponseRestartsWithSameBodyBeyondGrace() = runBlocking {
        val deliveries = mutableListOf<String>()
        val instants = listOf("2026-10-18T12:00:00Z", "2026-10-18T12:00:31Z")
        var rotations = 0
        val deliveredAt = mutableListOf<java.time.Instant>()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val body = request.body.readUtf8()
                synchronized(deliveries) {
                    if (deliveries.isEmpty()) rotations++ else assertTrue(body == deliveries.first())
                    deliveredAt.add(java.time.Instant.parse(instants[deliveries.size]))
                    deliveries.add(body)
                    return if (deliveries.size == 1) MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST)
                    else json(200, Gson().toJson(NativeRefreshFixtures.pair(generation = 8))).setHeader("Date", instants.last())
                }
            }
        }
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, repo.refreshAccess())
        val restarted = TokenStore(context, apiBase = { server.url("/").toString() }, requestIdFactory = { error("must reuse pending id") })
        restarted.loadCredentials()
        Network.build(restarted, server.url("/").toString())
        assertTrue(restarted.refreshSession(requireNotNull(restarted.refreshOwner())) is TokenStore.RefreshResult.Refreshed)
        assertEquals(2, deliveries.size)
        assertEquals(1, rotations)
        assertEquals(31L, java.time.Duration.between(deliveredAt.first(), deliveredAt.last()).seconds)
        assertEquals(8L, restarted.refreshOwner()?.refreshGeneration)
    }

    @Test fun cooldownResumesSamePendingOperation() = runBlocking {
        val deliveries = mutableListOf<String>()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                deliveries.add(request.body.readUtf8())
                return if (deliveries.size == 1) json(429, "{}").setHeader("Retry-After", "120")
                else json(200, Gson().toJson(NativeRefreshFixtures.pair(generation = 8)))
            }
        }
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, repo.refreshAccess())
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, repo.refreshAccess())
        assertEquals(1, server.requestCount)
        retryNow += 120
        assertEquals(DossierMDRepository.RefreshOutcome.OK, repo.refreshAccess())
        assertEquals(2, deliveries.size)
        assertTrue(deliveries.first() == deliveries.last())
        assertNull(tokens.pendingRefreshRequestId())
    }

    @Test fun stagingFailureBlocksResourceRetryAndReplay() = runSessionIo {
        NativeRefreshFixtures.saveRefreshOnly(tokens, NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        val predecessor = NativeRefreshFixtures.credentialBytes(tokens)
        assertNull(tokens.pendingRefreshRequestId())
        failCredentialWrite = true
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = json(200, Gson().toJson(NativeRefreshFixtures.pair(generation = 8)))
        }
        // Fail the FIRST pending write: an already-durable pending operation needs no rewrite.
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, repo.refreshAccess())
        assertEquals(0, server.requestCount)
        assertTrue(runCatching { repo.rawApi.me() }.isFailure)
        assertEquals(0, server.requestCount)
        assertEquals(ReplayOutcome.RETRY_LATER, drainOfflineQueue(repo) {})
        assertEquals(0, server.requestCount)
        assertTrue(owner == tokens.refreshOwner())
        assertNull(tokens.pendingRefreshRequestId())
        assertTrue(predecessor.contentEquals(NativeRefreshFixtures.credentialBytes(tokens)))
        assertEquals(1, requireNotNull(repo.offlineQueue()).snapshot().count { it.willReplay })
        assertEquals(0, keyDeletes)
    }

    @Test fun expiryAloneHoldsQueueAndOtherRefusalsWipe() = runBlocking {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = json(401, "{\"detail\":{\"code\":\"refresh_expired\"}}")
        }
        assertEquals(DossierMDRepository.RefreshOutcome.EXPIRED, repo.refreshAccess())
        assertNull(tokens.refreshOwner())
        assertEquals("user-1", vault.heldUser())
        assertEquals(0, keyDeletes)
        assertEquals(DossierMDRepository.HeldVault.RESUMED, repo.reconcileHeldVault("user-1"))
        assertEquals(captureKey, requireNotNull(repo.offlineQueue()).snapshot().single().idempotencyKey)
        tokens.save(NativeRefreshFixtures.pair())
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = json(401, "{\"detail\":{\"code\":\"revoked\"}}")
        }
        assertEquals(DossierMDRepository.RefreshOutcome.REJECTED, repo.refreshAccess())
        assertFalse(File(tmp.root, "user-1/queue.bin").exists())
        assertEquals(1, keyDeletes)
    }

    @Test fun newOwnerDoesNotJoinOldFlight() = runBlocking {
        val old = requireNotNull(tokens.refreshOwner())
        val first = async(Dispatchers.IO) { tokens.refreshSession(old) }
        try {
            assertTrue(arrived.await(10, TimeUnit.SECONDS))
            tokens.save(NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID))
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest) = json(503, "{}").also { posts.incrementAndGet() }
            }
            assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, repo.refreshAccess())
            release.countDown()
            assertEquals(TokenStore.RefreshResult.Rejected, first.await())
            assertEquals(2, posts.get())
            assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        } finally { release.countDown() }
    }

    @Test fun supersededWithNewDurableOwnerRetriesResourceOnce() = runBlocking {
        val owner = requireNotNull(tokens.refreshOwner())
        val reads = AtomicInteger()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.path == "/auth/refresh") {
                    runBlocking { assertTrue(tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8))) }
                    return json(409, "{\"detail\":{\"code\":\"refresh_superseded\"}}")
                }
                reads.incrementAndGet()
                return if (request.getHeader("Authorization") == "Bearer fixture-access-1")
                    json(200, "{\"id\":\"user-1\",\"email\":\"a@example.test\",\"display_name\":\"T\",\"units\":[{\"id\":\"family-1\",\"name\":\"F\"}]}")
                else json(401, "{}")
            }
        }
        assertEquals("user-1", repo.rawApi.me().id)
        assertEquals(2, reads.get())
        assertEquals(3, server.requestCount)
        assertFalse(tokens.requiresRefreshSignIn())
        assertEquals(0, keyDeletes)
    }

    @Test fun crashAfterExpiryHoldBeforeCredentialClear() = runBlocking {
        val held = CountDownLatch(1)
        val finish = CountDownLatch(1)
        val factory = requireNotNull(tokens.rejectionCleanupFactory)
        tokens.rejectionCleanupFactory = { reservation, refusal ->
            val cleanup = factory(reservation, refusal)
            val action: () -> Boolean = { val applied = cleanup(); held.countDown(); check(finish.await(10, TimeUnit.SECONDS)); applied }
            action
        }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = json(401, "{\"detail\":{\"code\":\"refresh_expired\"}}")
        }
        val owner = requireNotNull(tokens.refreshOwner())
        val attempt = async(Dispatchers.IO) { tokens.refreshSession(owner) }
        try {
            assertTrue(held.await(10, TimeUnit.SECONDS))
            val restarted = TokenStore(context, apiBase = { server.url("/").toString() })
            assertTrue(restarted.loadCredentials() is CredentialLoadState.Present)
            assertEquals("user-1", vault.heldUser())
            assertNull(vault.activeScope())
            assertTrue(File(tmp.root, "user-1/queue.bin").exists())
            assertEquals(0, keyDeletes)
        } finally { finish.countDown() }
        assertTrue(attempt.await() is TokenStore.RefreshResult.Refused)
    }

    @Test fun newLoginDuringExpiryCleanupKeepsNewScope() = runBlocking {
        val started = CountDownLatch(1)
        val finish = CountDownLatch(1)
        val previous = org.robolectric.util.ReflectionHelpers.getField<VaultRefreshGuard>(repo, "vaultPublication")
        repo.onReservedPublicationDetached = { started.countDown(); check(finish.await(10, TimeUnit.SECONDS)) }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = json(401, "{\"detail\":{\"code\":\"refresh_expired\"}}")
        }
        val owner = requireNotNull(tokens.refreshOwner())
        val attempt = async(Dispatchers.IO) { tokens.refreshSession(owner) }
        try {
            assertTrue(started.await(10, TimeUnit.SECONDS))
            tokens.save(NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID))
            vault.setActiveScope("user-2", "family-2")
            vault.write("user-2", "family-2", "members", "[]")
        } finally { finish.countDown() }
        assertEquals(TokenStore.RefreshResult.Unreachable, attempt.await())
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        assertEquals("user-2" to "family-2", vault.activeScope())
        assertEquals("[]", vault.read("user-2", "family-2", "members")?.first)
        assertEquals(0, keyDeletes)
        val current = org.robolectric.util.ReflectionHelpers.getField<VaultRefreshGuard>(repo, "vaultPublication")
        assertNotSame(previous, current)
        assertFalse(previous.active)
        assertTrue(current.active)
        assertNull(vault.heldUser())
    }

    @Test fun storageFailureBlocksResourceRetryAndReplay() = runSessionIo {
        val owner = requireNotNull(tokens.refreshOwner())
        val attempt = async(Dispatchers.IO) { runCatching { repo.rawApi.me() } }
        try {
            assertTrue(arrived.await(10, TimeUnit.SECONDS))
            val predecessor = NativeRefreshFixtures.credentialBytes(tokens)
            failCredentialWrite = true // staged successfully; fail the successor write after HTTP 200.
            release.countDown()
            assertTrue(attempt.await().isFailure)
            assertEquals(1, server.requestCount - posts.get()) // original resource only; no retry
            assertEquals(1, posts.get())
            assertEquals(ReplayOutcome.RETRY_LATER, drainOfflineQueue(repo) {})
            // The explicit drain retries the same durable refresh; neither resource is sent.
            assertEquals(2, posts.get())
            assertEquals(2, bodies.size)
            assertTrue(bodies.all { it.request_id == NativeRefreshFixtures.RID && it.refresh_token == owner.refresh })
            assertEquals(1, server.requestCount - posts.get())
            assertTrue(replayBearers.isEmpty())
            assertTrue(predecessor.contentEquals(NativeRefreshFixtures.credentialBytes(tokens)))
            assertEquals(owner.refreshGeneration, tokens.refreshOwner()?.refreshGeneration)
            assertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            assertEquals(1, requireNotNull(repo.offlineQueue()).snapshot().count { it.willReplay })
            assertEquals(0, keyDeletes)
        } finally { release.countDown() }
    }

    @Test fun restartAfterSuccessorCommitDoesNotSendPredecessor() = runBlocking {
        release.countDown()
        assertEquals(DossierMDRepository.RefreshOutcome.OK, repo.refreshAccess())
        val restarted = TokenStore(context, apiBase = { server.url("/").toString() })
        assertTrue(restarted.loadCredentials() is CredentialLoadState.Present)
        assertFalse(restarted.hasPendingRefresh())
        val clients = Network.build(restarted, server.url("/").toString())
        assertEquals("user-1", clients.service.me().id)
        assertEquals(1, posts.get())
        assertEquals(8L, restarted.refreshOwner()?.refreshGeneration)
    }

    @Test fun absentVaultAndRepeatedRetentionAreSafe() = runBlocking {
        val empty = OfflineVault(File(tmp.root, "never-created")) { requireNotNull(key) }
        assertTrue(empty.retainForReauthentication(empty.scopeStamp()))
        val original = requireNotNull(repo.offlineQueue()).snapshot().single().idempotencyKey
        assertTrue(vault.retainForReauthentication(vault.scopeStamp()))
        assertTrue(vault.retainForReauthentication(vault.scopeStamp()))
        assertEquals("user-1", vault.heldUser())
        assertEquals(DossierMDRepository.HeldVault.RESUMED, repo.reconcileHeldVault("user-1"))
        assertEquals(original, requireNotNull(repo.offlineQueue()).snapshot().single().idempotencyKey)
    }

    @Test fun staleScopeCannotClearCredentialsBeforeExpiryHold() = runBlocking {
        val factory = requireNotNull(tokens.rejectionCleanupFactory)
        tokens.rejectionCleanupFactory = { reservation, refusal ->
            val cleanup = factory(reservation, refusal)
            val action: () -> Boolean = {
                vault.setActiveScope("user-1", "family-2")
                cleanup()
            }
            action
        }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = json(401, "{\"detail\":{\"code\":\"refresh_expired\"}}")
        }
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, repo.refreshAccess())
        assertNotNull(tokens.refreshOwner())
        assertNull(vault.heldUser())
        assertEquals("user-1" to "family-2", vault.activeScope())
        assertEquals(0, keyDeletes)
        tokens.rejectionCleanupFactory = factory
        assertEquals(DossierMDRepository.RefreshOutcome.EXPIRED, repo.refreshAccess())
        assertNull(tokens.refreshOwner())
        assertEquals("user-1", vault.heldUser())
    }

    @Test fun lockedAndSupersededDrainsStopWithoutBackoff() = runBlocking {
        val plaintext = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.enablePinLock(PinLock.seal("246813", plaintext.toByteArray()), PinLock.sealFillerDuress(), "246813")
        tokens.clearMemory()
        assertEquals(ReplayOutcome.DONE, drainOfflineQueue(repo) {})
        tokens.unlockCredentials(plaintext, tokens.beginUnlock(), pin = "246813")
        tokens.markRefreshSuperseded(requireNotNull(tokens.refreshOwner()))
        assertEquals(ReplayOutcome.DONE, drainOfflineQueue(repo) {})
        assertEquals(0, server.requestCount)
        assertEquals(1, requireNotNull(repo.offlineQueue()).snapshot().count { it.willReplay })
    }

    @Test fun headlessRefusalFinalizesOnlyTheReservedOwner() = runBlocking {
        var finalized = 0
        val cleanup = tokens.onReservedSessionFinalized
        tokens.onReservedSessionFinalized = { cleanup(); finalized++ }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = json(401, "{\"detail\":{\"code\":\"revoked\"}}")
        }
        assertEquals(DossierMDRepository.RefreshOutcome.REJECTED, repo.refreshAccess())
        assertEquals(1, finalized)
        assertEquals(1, keyDeletes)
    }

    @Test fun cancelledReauthenticationKeepsHeldQueue() = runBlocking {
        tokens.markRefreshSuperseded(requireNotNull(tokens.refreshOwner()))
        assertTrue(repo.beginReauthentication())
        repo.abandonSignIn()
        assertEquals("user-1", vault.heldUser())
        assertEquals(0, keyDeletes)
        assertTrue(File(tmp.root, "user-1/queue.bin").exists())
        assertEquals(DossierMDRepository.HeldVault.RESUMED, repo.reconcileHeldVault("user-1"))
        assertEquals(captureKey, requireNotNull(repo.offlineQueue()).snapshot().single().idempotencyKey)
    }
}
