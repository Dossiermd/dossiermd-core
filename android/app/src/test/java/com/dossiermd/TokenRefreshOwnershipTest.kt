package com.dossiermd

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.ChangePasswordRequest
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.Network
import com.dossiermd.data.RefreshRefusal
import com.dossiermd.data.TokenPair
import com.dossiermd.data.NativeRefreshFixtures
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.google.gson.Gson
import java.io.IOException
import java.io.InterruptedIOException
import java.lang.reflect.Proxy
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlin.coroutines.Continuation
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
import kotlin.coroutines.intrinsics.intercepted
import kotlinx.coroutines.runBlocking
import okhttp3.Authenticator
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TokenRefreshOwnershipTest {
    @Test fun measurement401RefreshResendsTheFrozenBodyAndWriteKey() = runBlocking {
        tokens.save(TokenPair("old-access", "old-refresh"))
        val posts = java.util.concurrent.CopyOnWriteArrayList<Pair<String?, String>>()
        val refreshes = AtomicInteger()
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val answer = MockResponse().setHeader("Content-Type", "application/json")
                if (request.path == "/auth/refresh") {
                    refreshes.incrementAndGet()
                    return answer.setBody("""{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}""")
                }
                posts.add(request.getHeader("Idempotency-Key") to request.body.readUtf8())
                return if (request.getHeader("Authorization") == "Bearer old-access")
                    answer.setResponseCode(401).setBody("""{"detail":"expired"}""")
                else answer.setResponseCode(201).setBody("""{"id":"saved-1","idempotent_replay":true}""")
            }
        }
        try {
            val refreshApi = Retrofit.Builder().baseUrl(server.url("/"))
                .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
            val client = okhttp3.OkHttpClient.Builder().authenticator(authenticator(refreshApi)).addInterceptor { chain ->
                val owner = requireNotNull(tokens.refreshOwner())
                chain.proceed(chain.request().newBuilder().header("Authorization", "Bearer ${owner.access}")
                    .tag(TokenStore.RefreshOwner::class.java, owner).build())
            }.build()
            val api = Retrofit.Builder().baseUrl(server.url("/")).client(client)
                .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
            val context = RuntimeEnvironment.getApplication()
            val repo = DossierMDRepository(api, tokens, HealthConnectManager(context))
            val body = MeasurementCreate("mem-1", "weight", 72.5, measured_at = "2026-10-16T08:15:00Z")
            val json = """{ "member_id":"mem-1", "metric_type":"weight", "value":72.5, "measured_at":"2026-10-16T08:15:00Z" }"""
            val result = kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity("w2a-auth-reading",
                capturedAtEpochMs = 1_792_152_000_000L, ownerGeneration = tokens.formEpoch.value)) {
                repo.logMeasurement("family-1", body, confirmOffline = false, frozenBodyJson = json)
            }
            assertEquals(com.dossiermd.data.QuickLogOutcome.SYNCED, result)
            assertEquals(listOf("w2a-auth-reading" to json, "w2a-auth-reading" to json), posts.toList())
            assertEquals(1, refreshes.get()); assertTrue(repo.hasSession())
        } finally { server.shutdown() }
    }
    @get:Rule val tmp = TemporaryFolder()
    private val tokens = TokenStore(RuntimeEnvironment.getApplication())
    @After fun cleanup() { runBlocking { tokens.clear() } }

    // TWIN: ApiServiceAuthTests.testUnreadableCredentialsBeforeRequestAreUnreachable.
    @Test fun unreadableCredentialsBeforeRequestAreUnreachable() = runBlocking {
        tokens.save(TokenPair("old-access", "old-refresh"))
        var sent = false
        val client = Network.build(tokens).api.newBuilder().addInterceptor {
            sent = true
            unauthorized()
        }.build()
        tokens.beforeCredentialRead = { throw IllegalStateException("fixture") }
        try {
            val outcome = runCatching { client.newCall(Request.Builder().url("https://example.test/me").build()).execute() }
            assertTrue(outcome.exceptionOrNull() is IOException)
            assertTrue(OfflinePolicy.isUnreachable(outcome.exceptionOrNull()))
            assertFalse(sent)
        } finally { tokens.beforeCredentialRead = {} }
        assertTrue(tokens.credentialState() is com.dossiermd.data.CredentialLoadState.Present)
        assertEquals("old-refresh", tokens.refreshBlocking())
    }

    // TWIN: ApiServiceAuthTests.testUnreadableOwnerOn401IsUnreachableBeforeAndAfterRefresh.
    @Test fun unreadableOwnerOn401IsUnreachableBeforeAndAfterRefresh() = runBlocking {
        for (phase in listOf("beforeRefresh", "afterUnavailable", "afterRefused")) {
            val afterRefresh = phase != "beforeRefresh"
            tokens.beforeCredentialRead = {}
            tokens.clear(); tokens.save(TokenPair("old-access", "old-refresh"))
            val owner = requireNotNull(tokens.refreshOwner())
            var cleaned = false
            com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = true }
            var posts = 0
            val auth = authenticator(refreshService {
                posts++
                tokens.beforeCredentialRead = { throw IllegalStateException("fixture") }
                if (phase == "afterRefused") throw httpError(401, "application/json", "{\"detail\":{\"code\":\"revoked\"}}")
                throw IOException("fixture")
            })
            val response = unauthorized().newBuilder().request(unauthorized().request.newBuilder()
                .tag(TokenStore.RefreshOwner::class.java, owner).build()).build()
            if (!afterRefresh) tokens.beforeCredentialRead = { throw IllegalStateException("fixture") }
            try {
                assertFailedAsOffline(runCatching { auth.authenticate(null, response) })
                assertEquals(if (afterRefresh) 1 else 0, posts)
                assertFalse(cleaned)
                assertFalse(tokens.isCurrentRejection())
            } finally { tokens.beforeCredentialRead = {} }
            assertTrue(tokens.refreshOwner() == owner)
        }
    }

    @Test fun lateSuccessCannotReplaceAnotherAccount() = race(rejected = false, lock = false)
    @Test fun lateRejectionCannotClearAnotherAccount() = race(rejected = true, lock = false)
    @Test fun lateSuccessCannotUnlockTheApp() = race(rejected = false, lock = true)

    @Test fun currentRefreshPublishesAndOldRejectionCannotClearIt() = runBlocking {
        tokens.save(TokenPair("old-access", "old-refresh"))
        val owner = requireNotNull(tokens.refreshOwner())
        assertTrue(tokens.saveRefreshed(owner, TokenPair("fresh-access", "fresh-refresh")))
        assertFalse(tokens.rejectRefresh(owner))
        assertEquals("fresh-access", tokens.accessForOwner(owner))
    }

    @Test fun sameTokenReloginStillInvalidatesOldOwner() = runBlocking {
        tokens.save(TokenPair("old-access", "old-refresh"))
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.clear()
        tokens.save(TokenPair("old-access", "old-refresh"))
        assertFalse(tokens.saveRefreshed(owner, TokenPair("late-access", "late-refresh")))
        assertFalse(tokens.rejectRefresh(owner))
        assertNull(tokens.accessForOwner(owner))
    }

    @Test fun currentRejectionClearsTokensAndRunsCleanup() = runBlocking {
        tokens.save(TokenPair("old-access", "old-refresh"))
        var cleaned = false
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = true }
        assertTrue(tokens.rejectRefresh(requireNotNull(tokens.refreshOwner())))
        assertTrue(cleaned)
        assertTrue(tokens.isCurrentRejection())
        assertNull(tokens.accessBlocking())
        assertNull(tokens.refreshBlocking())
    }

    /**
     * The rejection cleanup must run with the session monitor FREE.
     *
     * It is `runBlocking { wipeOfflineVault() }` in the real app (DossierMDRepository's init), so
     * invoking it under the monitor deadlocks every request waiting on that same monitor from an
     * IO thread. Rather than reproduce the starvation (which needs a saturated dispatcher and is
     * inherently flaky), assert the property that makes it impossible: from inside the callback,
     * another thread can take the monitor and finish. Under the old code that thread is blocked
     * until the callback returns, so the inner latch times out and this fails.
     */
    @Test fun rejectionCleanupRunsWithoutHoldingTheSessionMonitor() = runBlocking {
        tokens.save(TokenPair("old-access", "old-refresh"))
        val probeStarted = CountDownLatch(1)
        val probeFinished = CountDownLatch(1)
        var probeFinishedDuringCleanup = false
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) {
            val probe = Thread {
                probeStarted.countDown()
                tokens.isCurrentRejection() // takes sessionMutationLock
                probeFinished.countDown()
            }
            probe.start()
            assertTrue(probeStarted.await(5, TimeUnit.SECONDS))
            probeFinishedDuringCleanup = probeFinished.await(5, TimeUnit.SECONDS)
        }
        assertTrue(tokens.rejectRefresh(requireNotNull(tokens.refreshOwner())))
        assertTrue(
            "The rejection cleanup held the session monitor — a vault wipe there deadlocks requests",
            probeFinishedDuringCleanup,
        )
        // The cleanup still ran to completion before rejectRefresh returned (clearBlocking's
        // callers assert the vault is wiped on the very next line).
        assertTrue(tokens.isCurrentRejection())
    }

    /**
     * Behaviour-preservation only — this one CANNOT fail on the pre-fix code, so read it as a
     * guard against the pair changing shape, never as coverage of the "one read, not two" claim.
     * The read count isn't observable: the store owns its DataStore (a file-private delegate,
     * nothing to inject), and a torn pair can't be provoked either, because every write to the
     * access/refresh keys already happens under the same monitor [refreshOwner] holds.
     */
    @Test fun refreshOwnerTakesBothTokensFromOneSnapshot() = runBlocking {
        tokens.save(TokenPair("paired-access", "paired-refresh"))
        val owner = requireNotNull(tokens.refreshOwner())
        assertEquals("paired-access", owner.access)
        assertEquals("paired-refresh", owner.refresh)
        // Locked: the pair comes from the one in-memory holder, not from disk (nothing is there).
        tokens.setMemoryTokens("mem-access", "mem-refresh")
        tokens.enablePinLock("sealed", "duress")
        val locked = requireNotNull(tokens.refreshOwner())
        assertEquals("mem-access", locked.access)
        assertEquals("mem-refresh", locked.refresh)
    }

    @Test fun queuedRejectionDoesNotBelongToANewerSealedAndRelockedLogin() = runBlocking {
        tokens.save(TokenPair("old-access", "old-refresh"))
        tokens.rejectRefresh(requireNotNull(tokens.refreshOwner()))
        assertTrue(tokens.isCurrentRejection())
        tokens.save(TokenPair("new-access", "new-refresh"))
        tokens.setMemoryTokens("new-access", "new-refresh")
        tokens.enablePinLock("new-sealed", "new-duress")
        tokens.clearMemory()
        assertNull(tokens.accessBlocking())
        assertNull(tokens.refreshBlocking())
        assertFalse(tokens.isCurrentRejection())
        assertTrue(tokens.pinMode)
        assertEquals("new-sealed", tokens.pinSealedRefresh())
    }

    private fun race(rejected: Boolean, lock: Boolean) {
        runBlocking { tokens.clear(); tokens.save(TokenPair("old-access", "old-refresh")) }
        if (lock) {
            runBlocking { NativeRefreshFixtures.armPinSession(tokens, TokenPair("old-access", "old-refresh")) }
            assertTrue(tokens.rotationReady(requireNotNull(tokens.refreshOwner())))
        }
        val started = CountDownLatch(1)
        val release = CountDownLatch(1)
        val service = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, _ ->
            check(method.name == "refresh")
            started.countDown()
            check(release.await(5, TimeUnit.SECONDS))
            // JSON, i.e. DossierMD itself: an appliance's HTML 401 no longer reaches rejectRefresh at
            // all, and this race must still exercise the ownership guard behind it.
            if (rejected) throw httpError(401, "application/json", """{"detail":"Invalid refresh token"}""")
            TokenPair("late-access", "late-refresh")
        } as ApiService
        tokens.configureRefresh(service, com.dossiermd.data.ApiEnvironment.baseUrl)
        val constructor = Class.forName("com.dossiermd.data.TokenAuthenticator").declaredConstructors.single()
        constructor.isAccessible = true
        val authenticator = constructor.newInstance(tokens) as Authenticator
        val response = Response.Builder().request(Request.Builder().url("https://example.test/me")
            .header("Authorization", "Bearer old-access").build()).protocol(Protocol.HTTP_1_1)
            .code(401).message("Unauthorized").build()
        val executor = Executors.newSingleThreadExecutor()
        try {
            val result = executor.submit<Request?> { authenticator.authenticate(null, response) }
            assertTrue(started.await(5, TimeUnit.SECONDS))
            if (lock) tokens.clearMemory()
            else runBlocking { tokens.clear(); tokens.save(TokenPair("new-access", "new-refresh")) }
            release.countDown()
            val failure = runCatching { result.get(5, TimeUnit.SECONDS) }.exceptionOrNull()
            assertTrue("A superseded request must fail without retrying another session", failure is java.util.concurrent.ExecutionException)
            assertEquals(java.io.IOException::class.java, failure?.cause?.javaClass)
            assertEquals("DossierMD is offline", failure?.cause?.message)
            assertEquals(if (lock) null else "new-access", tokens.accessBlocking())
            assertEquals(if (lock) null else "new-refresh", tokens.refreshBlocking())
        } finally {
            release.countDown()
            executor.shutdownNow()
        }
    }

    /**
     * Only DossierMD may end a DossierMD session. A CDN or WAF block page, an nginx
     * `deny`, or a self-hosted reverse-proxy auth gate answers the refresh POST with an HTML 403 —
     * and the authenticator used to treat any 401/403 as the server rejecting the refresh token:
     * `rejectRefresh` → clear the tokens → the rejection cleanup wipes the offline vault. The body
     * MUST be text/html here; a JSON one is DossierMD and is supposed to end the session.
     */
    @Test fun anHtml403OnRefreshDoesNotEndTheSession() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        var cleaned = false
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = true }
        val authenticator = authenticator(refreshService {
            throw httpError(403, "text/html; charset=utf-8", "<html><title>Access denied</title></html>")
        })
        val outcome = runCatching { authenticator.authenticate(null, unauthorized()) }
        assertFalse("an appliance's HTML 403 ran the session-rejection cleanup", cleaned)
        assertFalse(tokens.isCurrentRejection())
        assertEquals("old-access", tokens.accessBlocking())
        assertEquals("old-refresh", tokens.refreshBlocking())
        assertFailedAsOffline(outcome)
    }

    /** The half that costs the user data: the rejection cleanup deletes the whole vault tree, and
     *  the un-replayed write queue lives inside it (`<baseDir>/<userId>/queue.bin`). Wired to the
     *  real wipe, as DossierMDRepository's init wires it, so this fails on the lost entry itself. */
    @Test fun anHtml401FromAProxyDoesNotWipeTheQueue() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val key = SecretKeySpec(ByteArray(32) { (it * 7).toByte() }, "AES")
        val vault = OfflineVault(tmp.root) { key }
        val captured = OfflineQueue.PendingWrite(
            idempotencyKey = "key-1-aaaaaaaa",
            kind = "measurement",
            familyId = "family-1",
            pathSuffix = "measurements",
            bodyJson = """{"member_id":"m1","metric_type":"weight","value":1}""",
            capturedAtEpochMs = 1_000L,
        )
        runBlocking { vault.queue("user-1").enqueue(captured) }
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { vault.wipeAll() }
        val authenticator = authenticator(refreshService {
            throw httpError(401, "text/html", "<html><body>Sign in to continue</body></html>")
        })
        val outcome = runCatching { authenticator.authenticate(null, unauthorized()) }
        assertEquals(
            "a reverse proxy's HTML 401 wiped the entries still waiting to sync",
            listOf(captured),
            runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() },
        )
        assertEquals("old-refresh", tokens.refreshBlocking())
        assertFailedAsOffline(outcome)
    }

    /**
     * The refusal matrix: only DossierMD's own JSON 401/403 may end a session. Every
     * nonterminal answer (400, 409 `refresh_superseded`, 426, 429, 503) and a proxy's HTML 401/403
     * keep the refresh token and the unsent queue, wired to the real wipe. Twin: iOS
     * NativeRefreshFlightTests.testNonTerminalAndMalformedRepliesKeepPendingQueueAndKey (429, 503 and
     * proxy cases; its 400/409/426 rows are owed, tracked as an issue).
     */
    @Test fun nonterminalRefreshAnswersKeepTheQueueAndTheCredential() {
        val key = SecretKeySpec(ByteArray(32) { (it * 7).toByte() }, "AES")
        val vault = OfflineVault(tmp.root) { key }
        val captured = OfflineQueue.PendingWrite(
            idempotencyKey = "key-matrix-aaaa",
            kind = "measurement",
            familyId = "family-1",
            pathSuffix = "measurements",
            bodyJson = """{"member_id":"m1","metric_type":"weight","value":1}""",
            capturedAtEpochMs = 1_000L,
        )
        runBlocking { vault.queue("user-1").enqueue(captured) }
        val superseded = """{"detail":{"code":"refresh_superseded","message":"Sign in again to continue."}}"""
        val cases = listOf(400, 409, 426, 429, 503).map { it to ("application/json" to superseded) } +
            listOf(401, 403).map { it to ("text/html" to "<html>proxy</html>") }
        for ((status, answer) in cases) {
            runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
            var cleaned = false
            com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = true; vault.wipeAll() }
            runCatching {
                authenticator(refreshService { throw httpError(status, answer.first, answer.second) })
                    .authenticate(null, unauthorized())
            }
            assertFalse("$status ran the session-ending cleanup", cleaned)
            assertEquals("$status lost the refresh credential", "old-refresh", tokens.refreshBlocking())
            assertEquals("$status lost the unsent queue", listOf(captured),
                runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() })
        }
    }

    /**
     * A refresh that could not reach DossierMD fails the call as OFFLINE. It used to hand back the
     * 401 it was called with, and that 401 is DossierMD's own JSON "access expired", which
     * [OfflinePolicy.isUnreachable] correctly refuses. So when the 15-minute access token expired
     * on a bad link, the vaulted read skipped the snapshot and a quick-log was refused rather than
     * queued. The offline paths were skipped exactly when they were needed.
     */
    @Test fun aRefreshThatCouldNotReachDossierMDFailsTheCallAsOffline() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val couldNotReach = listOf<() -> Nothing>(
            { throw java.net.SocketTimeoutException("timeout") },
            { throw httpError(503, "text/html", "<html>Service unavailable</html>") },
            { throw httpError(403, "text/html", "<html>Access denied</html>") },
        )
        couldNotReach.forEach { failure ->
            assertFailedAsOffline(runCatching { authenticator(refreshService(failure)).authenticate(null, unauthorized()) })
        }
        assertEquals("old-refresh", tokens.refreshBlocking())
    }

    /**
     * A 200 that is JSON but not a token pair, e.g. a gateway's `{"status":"maintenance"}` in front
     * of a self-hosted server, comes out of Gson as a TokenPair with NULL fields, because no
     * constructor runs. Publishing it deleted both tokens, since DataStore removes a key that is set
     * to null. Nothing rejected the session, yet the next cold start found none and wiped the vault
     * and the unsent queue.
     */
    @Test fun aRefreshAnswerWithNoTokensDoesNotEndTheSession() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        var cleaned = false
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = true }
        val tokenless = Gson().fromJson("""{"status":"maintenance"}""", TokenPair::class.java)
        val outcome = runCatching { authenticator(refreshService { tokenless }).authenticate(null, unauthorized()) }
        assertEquals("a gateway's tokenless 200 deleted the refresh token", "old-refresh", tokens.refreshBlocking())
        assertEquals("old-access", tokens.accessBlocking())
        assertFalse(cleaned)
        assertFailedAsOffline(outcome)
    }

    /** The same answer on the unlock path (DossierMDRepository.refreshAccess also publishes through
     *  saveRefreshed), with the app lock on. There it used to empty the in-memory session. It must
     *  fail as an IOException, which refreshAccess reads as OFFLINE. A plain `false` would read as
     *  "owner changed" there, which that path turns into a CancellationException. */
    @Test fun aLockedSessionSurvivesARefreshAnswerWithNoTokens() {
        tokens.setMemoryTokens("mem-access", "mem-refresh")
        runBlocking { tokens.enablePinLock("sealed", "duress") }
        val owner = requireNotNull(tokens.refreshOwner())
        val tokenless = Gson().fromJson("{}", TokenPair::class.java)
        val outcome = runCatching { runBlocking { tokens.saveRefreshed(owner, tokenless) } }
        assertEquals("mem-refresh", tokens.refreshBlocking())
        assertEquals("mem-access", tokens.accessBlocking())
        assertTrue("got $outcome", outcome.exceptionOrNull() is IOException)
    }

    /**
     * Every 401 waits on the refresh POST, and the socket timeouts do not bound it. They apply per
     * read and per route, and DNS is not covered at all. So a refresh started on a network that had
     * stopped routing held every caller, and each caller's main-client permit, with no ceiling.
     * The refresh client gets a whole-call bound. The main client deliberately gets none: it carries
     * uploads and archive downloads, and its bound lives at the call sites.
     */
    @Test fun theRefreshPostIsBoundedButTheMainClientIsNot() {
        val clients = Network.build(tokens)
        assertEquals(OfflinePolicy.READ_DEADLINE_MS, clients.refresh.callTimeoutMillis.toLong())
        assertEquals("the main client's bound lives at its call sites", 0, clients.api.callTimeoutMillis)
    }

    /**
     * A caller parked on another caller's refresh can be interrupted, for example by an executor
     * being shut down, or by a synchronous execute() on a worker that is being stopped. That must
     * fail ONE call the way a lost connection does, not raise a raw InterruptedException. A
     * synchronous caller that catches IOException does not catch it, and OkHttp's async path wraps
     * it in a failure that OfflinePolicy cannot tell from a server error.
     */
    @Test fun anInterruptedAuthenticatorWaitFailsLikeALostConnectionWithoutCancellingOtherWaiters() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val owner = requireNotNull(tokens.refreshOwner())
        val leading = CountDownLatch(1)
        val release = CountDownLatch(1)
        val leader = Thread { tokens.refreshOnce(owner) {
            leading.countDown()
            check(release.await(10, TimeUnit.SECONDS))
            runBlocking { tokens.saveRefreshed(owner, TokenPair("fresh-access", "fresh-refresh")) }
            TokenStore.RefreshResult.Refreshed("fresh-access")
        } }
        val auth = authenticator(refreshService { error("a joined waiter must never POST") })
        var thrown: Throwable? = null
        var stillInterrupted = false
        var survivorResult: Result<Request?>? = null
        val follower = Thread {
            try {
                auth.authenticate(null, unauthorized().newBuilder().body("{}".toResponseBody()).build())
            } catch (t: Throwable) {
                thrown = t
                stillInterrupted = Thread.currentThread().isInterrupted
            }
        }
        val survivor = Thread { survivorResult = runCatching { auth.authenticate(null, unauthorized()) } }
        try {
            leader.start()
            assertTrue(leading.await(5, TimeUnit.SECONDS))
            follower.start()
            awaitUntil("the second caller never joined the flight") { waitingOnAFlight(follower) }
            survivor.start()
            awaitUntil("the surviving caller never joined the flight") { waitingOnAFlight(survivor) }
            follower.interrupt()
            follower.join(5_000)
            assertTrue("got $thrown", thrown is InterruptedIOException)
            assertTrue("the authenticator must preserve the wait interruption", thrown?.cause is InterruptedException)
            assertTrue(OfflinePolicy.isUnreachable(thrown))
            assertTrue("the interrupt belongs to whoever owns the thread", stillInterrupted)
            assertEquals(owner, tokens.refreshOwner())
            assertFalse(tokens.isCurrentRejection())
            release.countDown()
            survivor.join(5_000)
            assertEquals("Bearer fresh-access", survivorResult?.getOrThrow()?.header("Authorization"))
            assertEquals("fresh-refresh", tokens.refreshBlocking())
        } finally {
            release.countDown()
            leader.join(5_000)
            follower.join(5_000)
            survivor.join(5_000)
        }
    }

    /** The guard on the gate above: DossierMD's own JSON 401 on the refresh still ends the session
     *  and still runs the cleanup. Green before and after the 401/403 fix — it pins that the fix narrowed
     *  the gate rather than removing it. */
    @Test fun aJsonRejectionOnRefreshStillEndsTheSession() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        var cleaned = false
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = true }
        val authenticator = authenticator(refreshService {
            throw httpError(401, "application/json", """{"detail":"Invalid refresh token"}""")
        })
        assertNull(authenticator.authenticate(null, unauthorized()))
        assertTrue(cleaned)
        assertTrue(tokens.isCurrentRejection())
        assertNull(tokens.refreshBlocking())
    }

    /** The refusal reason travels with the rejection: the cleanup is told WHY, so
     *  Can keep the vault and queue for `refresh_expired` alone. */
    @Test fun aRejectedRefreshHandsItsReasonToTheCleanup() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        var received: RefreshRefusal? = null
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { received = it }
        val authenticator = authenticator(refreshService {
            throw httpError(401, "application/json", """{"detail":{"code":"refresh_expired","message":"Session expired"}}""")
        })
        assertNull(authenticator.authenticate(null, unauthorized()))
        assertEquals(RefreshRefusal.EXPIRED, received)
        assertTrue(tokens.isCurrentRejection())
        assertNull(tokens.refreshBlocking())
    }

    // --- The credential-change fence ------------------------------------
    //
    // Once the server commits a password change it has bumped token_version, so every token this
    // device holds is dead until the change's own answer arrives. Any other request that 401s in
    // that window gets its refresh refused as DossierMD's JSON 401 `revoked`, and that used to sign
    // out and wipe the vault and the unsent queue; the pair then arrived to find no session.

    private val postChange = """{"access_token":"post-access","refresh_token":"post.change.token","token_type":"bearer"}"""
    private val revoked = """{"detail":{"code":"revoked","message":"Please sign in again."}}"""

    /** A repository over a server whose change-password answer waits for [release]. */
    private inner class GatedChangePassword(code: Int, body: String) {
        val arrived = CountDownLatch(1)
        val release = CountDownLatch(1)
        val server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    check(request.path == "/auth/change-password") { "unexpected ${request.path}" }
                    arrived.countDown()
                    check(release.await(10, TimeUnit.SECONDS))
                    return MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)
                }
            }
        }
        val repo = DossierMDRepository(
            Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson)).build()
                .create(ApiService::class.java),
            tokens,
            HealthConnectManager(RuntimeEnvironment.getApplication()),
        )

        /** Start the change on its own thread and return once the server holds it. */
        fun start(pool: java.util.concurrent.ExecutorService): java.util.concurrent.Future<Result<Unit>> {
            val change = pool.submit<Result<Unit>> {
                runCatching { runBlocking { repo.changePassword(ChangePasswordRequest("the-current-one", "a-new-password-123")) } }
            }
            assertTrue("the change never reached the server", arrived.await(10, TimeUnit.SECONDS))
            return change
        }
    }

    @Test fun aRefusedRefreshDuringAPasswordChangeDoesNotSignOut() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val signedIn = requireNotNull(tokens.refreshOwner()).generation
        val gate = GatedChangePassword(200, postChange)
        var cleaned: RefreshRefusal? = null
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = it }
        val pool = Executors.newSingleThreadExecutor()
        try {
            val change = gate.start(pool)
            // A concurrent /me with the pre-change access token: 401, and its refresh is refused.
            val me = runCatching { authenticator(refreshService { throw httpError(401, "application/json", revoked) }).authenticate(null, unauthorized()) }
            assertFailedAsOffline(me)
            assertNull("a refusal during the change ran the sign-out cleanup", cleaned)
            assertEquals("old-refresh", tokens.refreshBlocking())

            gate.release.countDown()
            change.get(10, TimeUnit.SECONDS).getOrThrow()
            assertEquals("the change's pair must be what the store holds", "post.change.token", tokens.refreshBlocking())
            assertEquals("post-access", tokens.accessBlocking())
            assertEquals("the same login continues", signedIn, requireNotNull(tokens.refreshOwner()).generation)
            assertNull("the deferred refusal ran after the pair published", cleaned)
            assertFalse(tokens.isCurrentRejection())
        } finally {
            gate.release.countDown()
            pool.shutdownNow()
            gate.server.shutdown()
        }
    }

    /** The fence defers a refusal; it does not swallow one. A change that fails leaves nothing
     *  that would make the refusal stale, so it is applied when the change ends. */
    @Test fun aRefusedRefreshDuringAFailedPasswordChangeStillSignsOut() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val gate = GatedChangePassword(403, """{"detail":"current password is incorrect"}""")
        var cleaned: RefreshRefusal? = null
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = it }
        val pool = Executors.newSingleThreadExecutor()
        try {
            val change = gate.start(pool)
            runCatching { authenticator(refreshService { throw httpError(401, "application/json", revoked) }).authenticate(null, unauthorized()) }

            gate.release.countDown()
            val failure = change.get(10, TimeUnit.SECONDS).exceptionOrNull()
            assertTrue("got $failure", failure is retrofit2.HttpException && failure.code() == 403)
            assertEquals("the refusal must still end the session", RefreshRefusal.REVOKED, cleaned)
            assertTrue(tokens.isCurrentRejection())
            assertNull(tokens.refreshBlocking())
        } finally {
            gate.release.countDown()
            pool.shutdownNow()
            gate.server.shutdown()
        }
    }

    /**
     * Two changes for one login overlap: the answer to change A is slow, the user
     * cancels, reopens the dialog and saves again (B). The fence held one slot per generation, so
     * B's begin reset A's, and B's failure closed the fence for both and applied the refusal:
     * the session and its unsent work were wiped while A's pair, the only live credential, was
     * still on the wire, and A then found no session to publish into. Changes are serialised, so
     * B waits for A; by then A's pair has published and B is answered on its own.
     */
    @Test fun anOverlappingSecondChangeCannotApplyARefusalTheFirstMakesStale() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val signedIn = requireNotNull(tokens.refreshOwner()).generation
        val arrivedA = CountDownLatch(1)
        val releaseA = CountDownLatch(1)
        val arrivedB = CountDownLatch(1)
        val requests = AtomicInteger()
        val server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    check(request.path == "/auth/change-password") { "unexpected ${request.path}" }
                    return if (requests.incrementAndGet() == 1) {
                        arrivedA.countDown()
                        check(releaseA.await(10, TimeUnit.SECONDS))
                        MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(postChange)
                    } else {
                        // B: its current password is the one A just replaced.
                        arrivedB.countDown()
                        MockResponse().setResponseCode(403).setHeader("Content-Type", "application/json")
                            .setBody("""{"detail":"current password is incorrect"}""")
                    }
                }
            }
        }
        val repo = DossierMDRepository(
            Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson)).build()
                .create(ApiService::class.java),
            tokens,
            HealthConnectManager(RuntimeEnvironment.getApplication()),
        )
        var cleaned: RefreshRefusal? = null
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { cleaned = it }
        val pool = Executors.newFixedThreadPool(2)
        fun change() = pool.submit<Result<Unit>> {
            runCatching { runBlocking { repo.changePassword(ChangePasswordRequest("the-current-one", "a-new-password-123")) } }
        }
        try {
            val a = change()
            assertTrue("change A never reached the server", arrivedA.await(10, TimeUnit.SECONDS))
            val b = change()
            // Unserialised, B reaches the server and fails at once, closing the fence; serialised,
            // it waits behind A and this bounded wait simply lapses.
            if (arrivedB.await(2, TimeUnit.SECONDS)) b.get(10, TimeUnit.SECONDS)
            // A concurrent /me with the pre-change access token: 401, and its refresh is refused.
            runCatching { authenticator(refreshService { throw httpError(401, "application/json", revoked) }).authenticate(null, unauthorized()) }

            releaseA.countDown()
            a.get(10, TimeUnit.SECONDS).getOrThrow()
            val second = b.get(10, TimeUnit.SECONDS).exceptionOrNull()
            assertTrue("got $second", second is retrofit2.HttpException && second.code() == 403)
            assertNull("an overlapping change applied a refusal A's pair made stale", cleaned)
            assertFalse(tokens.isCurrentRejection())
            assertEquals("A's pair must be what the store holds", "post.change.token", tokens.refreshBlocking())
            assertEquals("the same login continues", signedIn, requireNotNull(tokens.refreshOwner()).generation)
        } finally {
            releaseA.countDown()
            pool.shutdownNow()
            server.shutdown()
        }
    }

    /**
     * A refresh minted before the change can publish between the change reading the
     * current owner and saving its pair. The save then refuses (the owner rotated), and the dialog
     * closed as a success while the store held dead tokens. A refusal for the SAME generation only
     * means the owner rotated underneath, so the change must publish again. A rotator thread keeps
     * rotating pre-change tokens until it sees the change's pair; it can only lose to it.
     */
    @Test fun aRefreshPublishedMidChangeDoesNotDropThePair() {
        val server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse =
                    MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(postChange)
            }
        }
        val repo = DossierMDRepository(
            Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson)).build()
                .create(ApiService::class.java),
            tokens,
            HealthConnectManager(RuntimeEnvironment.getApplication()),
        )
        try {
            repeat(30) { round ->
                runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
                val signedIn = requireNotNull(tokens.refreshOwner()).generation
                val stop = java.util.concurrent.atomic.AtomicBoolean(false)
                val rotator = Thread {
                    var i = 0
                    while (!stop.get()) {
                        val owner = tokens.refreshOwner() ?: break
                        if (owner.refresh == "post.change.token") break
                        runBlocking { tokens.saveRefreshed(owner, TokenPair("a-$round-$i", "r-$round-$i")) }
                        i++
                    }
                }
                rotator.start()
                try {
                    runBlocking { repo.changePassword(ChangePasswordRequest("the-current-one", "a-new-password-123")) }
                } finally {
                    stop.set(true)
                    rotator.join(10_000)
                }
                assertEquals("round $round: the change's pair was dropped", "post.change.token", tokens.refreshBlocking())
                assertEquals(signedIn, requireNotNull(tokens.refreshOwner()).generation)
            }
        } finally {
            server.shutdown()
        }
    }

    /**
     * Single-flight. When the access token expires, every call in flight 401s at
     * once and each reaches the authenticator before the first refresh has published. Each used to
     * POST its own refresh; on a slow server the extras queued behind the refresh client's
     * dispatcher while holding their main-client permits, pushing ordinary reads past the screen
     * deadline and flipping the app to "Offline" on a connection that was answering.
     */
    @Test fun concurrentUnauthorizedCallsIssueOneRefresh() {
        val burst = burstOf401s { TokenPair("fresh-access", "fresh-refresh") }
        assertEquals("refresh POSTs for one expired token", 1, burst.posts)
        burst.outcomes.forEach { assertEquals("Bearer fresh-access", it.getOrThrow()?.header("Authorization")) }
        assertEquals("fresh-refresh", tokens.refreshBlocking())
    }

    /** ...and they share a FAILED outcome too. A server that is down answers one refresh, not one
     *  per waiting call, and every caller fails as offline with the session intact. */
    @Test fun concurrentUnauthorizedCallsShareOneFailedRefresh() {
        val burst = burstOf401s { throw httpError(503, "text/html", "<html>Bad gateway</html>") }
        assertEquals("refresh POSTs for one expired token", 1, burst.posts)
        burst.outcomes.forEach { assertFailedAsOffline(it) }
        assertEquals("old-refresh", tokens.refreshBlocking())
    }

    // TWIN: Swift testAnAppLockBeforeThe401ReadsAsOffline and testASessionReplacedBeforeThe401IsNotRefreshed.
    @Test fun a401StandsAfterASignOutButReadsAsOfflineAfterAnAppLock() {
        for (signedOut in listOf(false, true)) {
            runBlocking { tokens.clear(); tokens.save(TokenPair("old-access", "old-refresh")) }
            val server = MockWebServer()
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (signedOut) runBlocking { tokens.clear() } else tokens.clearMemory()
                    return MockResponse().setResponseCode(401).setHeader("Content-Type", "application/json")
                        .setBody("""{"detail":"token expired"}""")
                }
            }
            try {
                val outcome = runCatching {
                    Network.build(tokens).api.newCall(Request.Builder().url(server.url("/me")).build()).execute().use { it.code }
                }
                if (signedOut) assertEquals(401, outcome.getOrThrow())
                else assertTrue("$outcome", OfflinePolicy.isUnreachable(outcome.exceptionOrNull()))
                assertEquals("nothing is refreshed", 1, server.requestCount)
            } finally { server.shutdown() }
        }
    }

    // TWIN: Swift TokenRefreshAcrossClientsTests.testATokenPublishedDuringAFailedRefreshIsUsed.
    @Test fun aTokenPublishedDuringAFailedRefreshIsUsed() {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val retry = authenticator(refreshService {
            runBlocking { assertTrue(tokens.saveRefreshed(requireNotNull(tokens.refreshOwner()), TokenPair("side-access", "side-refresh"))) }
            throw httpError(503, "text/html", "<html>Service unavailable</html>")
        }).authenticate(null, unauthorized())
        assertEquals("Bearer side-access", retry?.header("Authorization"))
        assertEquals("side-refresh", tokens.refreshBlocking())
    }

    @Test fun twentyUnauthorizedReadsShareAdmissionWaitAndSubsequentReadsSendNoRefresh() {
        for ((status, body) in listOf(429 to "{}", 503 to """{"detail":{"code":"security_store_unavailable"}}""")) {
            val burst = burstOf401s(callers = 20) { throw httpError(status, "application/json", body) }
            assertEquals(1, burst.posts)
            val retry = (burst.outcomes.first().exceptionOrNull() as com.dossiermd.data.RefreshDeferredIOException).retry
            burst.outcomes.forEach {
                assertFailedAsOffline(it)
                assertEquals(retry, (it.exceptionOrNull() as com.dossiermd.data.RefreshDeferredIOException).retry)
            }
            var additionalPosts = 0
            val again = authenticator(refreshService { additionalPosts++; error("cooldown sent a POST") })
            repeat(20) { assertFailedAsOffline(runCatching { again.authenticate(null, unauthorized()) }) }
            assertEquals(0, additionalPosts)
            assertEquals("old-refresh", tokens.refreshBlocking())
        }
    }

    private class Burst(val posts: Int, val outcomes: List<Result<Request?>>)

    /** [callers] authenticator threads 401 on the same expired token at the same moment. The refresh
     *  POST stalls until the burst is released, so on the unfixed code every caller reaches it. */
    private fun burstOf401s(callers: Int = 6, answer: () -> TokenPair): Burst {
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val posts = AtomicInteger()
        val release = CountDownLatch(1)
        val authenticator = authenticator(refreshService {
            posts.incrementAndGet()
            check(release.await(10, TimeUnit.SECONDS))
            answer()
        })
        val threads = CopyOnWriteArrayList<Thread>()
        val pool = Executors.newFixedThreadPool(callers) { task -> Thread(task).also { threads += it } }
        try {
            val go = CountDownLatch(1)
            val results = List(callers) {
                pool.submit<Result<Request?>> { go.await(); runCatching { authenticator.authenticate(null, unauthorized()) } }
            }
            go.countDown()
            // Hold the POST until EVERY caller has decided: each one has either POSTed or is parked
            // on a flight. That state is reached both before the fix (every caller POSTs) and after
            // it (one POSTs, the rest park). A fixed window would let a slow CI thread arrive after
            // the flight had ended and legitimately start a second one.
            awaitUntil("callers never settled (posts=${posts.get()})") {
                posts.get() > 0 && posts.get() + threads.count { waitingOnAFlight(it) } >= callers
            }
            release.countDown()
            return Burst(posts.get(), results.map { it.get(10, TimeUnit.SECONDS) })
        } finally {
            release.countDown()
            pool.shutdownNow()
        }
    }

    /** True once [thread] is parked in [TokenStore.refreshOnce], waiting on another caller's flight.
     *  From that point it can no longer start a refresh of its own. */
    private fun waitingOnAFlight(thread: Thread): Boolean {
        val stack = thread.stackTrace
        val await = stack.indexOfFirst { it.className == CountDownLatch::class.java.name && it.methodName == "await" }
        val caller = stack.getOrNull(await + 1) ?: return false
        return await >= 0 && caller.className == TokenStore::class.java.name && caller.methodName == "refreshOnce"
    }

    private fun awaitUntil(failure: String, condition: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10)
        while (!condition()) {
            check(System.nanoTime() < deadline) { failure }
            Thread.sleep(5)
        }
    }

    /** The call must fail as "could not reach DossierMD". It must not be handed back DossierMD's own
     *  401, and it must not carry anything that reads as a rejection: quickLog refuses to queue an
     *  IOException whose cause chain [OfflinePolicy.isSessionRejected] accepts. */
    private fun assertFailedAsOffline(outcome: Result<Request?>) {
        val error = outcome.exceptionOrNull()
            ?: throw AssertionError("the call was handed ${outcome.getOrNull() ?: "DossierMD's own 401"} instead of failing as offline")
        assertTrue("$error is not an IOException, which OkHttp needs in order to fail the one call", error is IOException)
        assertTrue("$error does not read as 'could not reach DossierMD'", OfflinePolicy.isUnreachable(error))
        assertFalse("$error reads as DossierMD ending the session", OfflinePolicy.isSessionRejected(error))
    }

    private fun refreshService(answer: () -> TokenPair): ApiService =
        Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, args ->
            check(method.name == "refresh")
            try {
                answer()
            } catch (e: IOException) {
                // Delivered as Retrofit delivers a transport failure: through the continuation. Thrown
                // from a proxy, a checked exception would arrive wrapped in UndeclaredThrowableException.
                @Suppress("UNCHECKED_CAST")
                (args.last() as Continuation<Any?>).intercepted().resumeWith(Result.failure(e))
                COROUTINE_SUSPENDED
            }
        } as ApiService

    private fun authenticator(service: ApiService): Authenticator {
        tokens.configureRefresh(service, com.dossiermd.data.ApiEnvironment.baseUrl)
        val constructor = Class.forName("com.dossiermd.data.TokenAuthenticator").declaredConstructors.single()
        constructor.isAccessible = true
        return constructor.newInstance(tokens) as Authenticator
    }

    private fun unauthorized(): Response = Response.Builder().request(Request.Builder().url("https://example.test/me")
        .header("Authorization", "Bearer old-access").build()).protocol(Protocol.HTTP_1_1)
        .code(401).message("Unauthorized").build()

    /** Built with an explicit content type: the fake API server hard-codes JSON, and a test of the
     *  appliance case built on it would prove nothing. */
    private fun httpError(code: Int, contentType: String, body: String) =
        retrofit2.HttpException(retrofit2.Response.error<Any>(code, body.toResponseBody(contentType.toMediaType())))
    // TWIN: Swift TokenRefreshOwnershipTests — server sid/generation publication fences.
    @Test fun onlyTheCredentialFenceCanReplaceSidAtGenerationZero() = runBlocking {
        var failWrite = false
        val tokens = TokenStore(RuntimeEnvironment.getApplication(), apiBase = { NativeRefreshFixtures.BASE },
            beforeCredentialWrite = { if (failWrite) throw IOException("fixture") })
        tokens.clear()

        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.prepareRefresh(owner)
        val replacement = NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID)
        expectStorageUnavailable { tokens.saveRefreshed(owner, replacement) }
        assertFalse(tokens.publishCredentialPair(owner, replacement))
        tokens.beginCredentialChange(owner)
        assertFalse(tokens.rejectRefresh(owner, RefreshRefusal.REVOKED))
        val published = tokens.publishCredentialPair(owner, replacement)
        tokens.endCredentialChange(owner, published)
        assertTrue(published)
        assertEquals(owner.generation, tokens.refreshOwner()?.generation)
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        assertEquals(0L, tokens.refreshOwner()?.refreshGeneration)
        assertFalse(tokens.hasPendingRefresh())
        assertFalse(tokens.rejectRefresh(owner))
        assertFalse(tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8)))
    }

    @Test fun serverGenerationValidationAndIdenticalRetry() = runBlocking {
        var failWrite = false
        val tokens = TokenStore(RuntimeEnvironment.getApplication(), apiBase = { NativeRefreshFixtures.BASE },
            beforeCredentialWrite = { if (failWrite) throw IOException("fixture") })
        tokens.clear()

        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        expectStorageUnavailable { tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 6)) }
        expectStorageUnavailable { tokens.saveRefreshed(owner, NativeRefreshFixtures.pair().copy(refresh_token = NativeRefreshFixtures.R1)) }
        expectStorageUnavailable { tokens.saveRefreshed(owner, NativeRefreshFixtures.legacyPair()) }
        assertTrue(tokens.saveRefreshed(owner, NativeRefreshFixtures.pair()))
        assertTrue(tokens.saveRefreshed(requireNotNull(tokens.refreshOwner()), NativeRefreshFixtures.pair(generation = 8)))
    }

    @Test fun replacementWriteFailureDoesNotDropDeferredRefusal() = runBlocking {
        var failWrite = false
        val tokens = TokenStore(RuntimeEnvironment.getApplication(), apiBase = { NativeRefreshFixtures.BASE },
            beforeCredentialWrite = { if (failWrite) throw IOException("fixture") })
        tokens.clear()

        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        assertFalse(tokens.rejectRefresh(owner, RefreshRefusal.REVOKED))
        failWrite = true
        expectStorageUnavailable { tokens.publishCredentialPair(owner, NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID)) }
        tokens.endCredentialChange(owner, false)
        assertNull(tokens.refreshOwner())
    }
    private suspend fun expectStorageUnavailable(block: suspend () -> Any?) {
        try { block(); fail("expected unavailable") } catch (_: IOException) {}
    }

}
