package com.dossiermd.data

import java.lang.reflect.Proxy
import kotlinx.coroutines.runBlocking
import okhttp3.Authenticator
import okhttp3.Call
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit

/** The More tab starts seven concurrent reads against a client that defaulted to five per host,
 *  while the token refresh was itself queued on that dispatcher — so the app wedged until it was
 *  force-quit.
 *
 *  Robolectric only because [TokenStore] takes a Context; the held-response regression uses a local MockWebServer. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class NetworkDispatchTest {
    private var credentialBase = ApiEnvironment.baseUrl
    private val tokens = TokenStore(RuntimeEnvironment.getApplication(), apiBase = { credentialBase })
    @After fun cleanup() { runBlocking { tokens.clear() } }

    // TWIN: iOS ApiServiceAuthTests.testRecoveryAcknowledgement401IsNeverRefreshedOrReplayed.
    @Test fun recoveryAcknowledgement401IsNeverRefreshedOrReplayed() {
        val server = okhttp3.mockwebserver.MockWebServer()
        val acknowledgements = java.util.concurrent.atomic.AtomicInteger()
        val refreshes = java.util.concurrent.atomic.AtomicInteger()
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): okhttp3.mockwebserver.MockResponse {
                if (request.path == "/auth/refresh") {
                    refreshes.incrementAndGet()
                    return okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                        .setBody("""{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}""")
                }
                assertEquals("/auth/2fa/recovery/acknowledge", request.path)
                acknowledgements.incrementAndGet()
                return if (request.getHeader("Authorization") == "Bearer fresh-access") {
                    okhttp3.mockwebserver.MockResponse().setResponseCode(204)
                } else {
                    okhttp3.mockwebserver.MockResponse().setResponseCode(401)
                        .setHeader("Content-Type", "application/json").setBody("""{"detail":"token expired"}""")
                }
            }
        }
        credentialBase = server.url("/").toString()
        val clients = Network.build(tokens, credentialBase)
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val owner = tokens.refreshOwner()!!
        try {
            val error = runCatching {
                runBlocking {
                    clients.service.twofaAcknowledge(
                        TwoFARecoveryAcknowledgeRequest("00000000-0000-4000-8000-000000000001", true),
                    )
                }
            }.exceptionOrNull()
            assertTrue(error is retrofit2.HttpException)
            assertEquals(401, (error as retrofit2.HttpException).code())
            assertEquals(1, acknowledgements.get())
            assertEquals(0, refreshes.get())
            assertEquals(owner, tokens.refreshOwner())
        } finally {
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    @Test fun `the api client allows more concurrent calls than the app starts at once`() {
        val d = Network.build(tokens).api.dispatcher
        // More alone starts 7 (one fanning out 3 more) plus two always-mounted reads.
        assertTrue("maxRequestsPerHost=${d.maxRequestsPerHost}", d.maxRequestsPerHost >= 20)
        assertTrue("maxRequests=${d.maxRequests}", d.maxRequests >= d.maxRequestsPerHost)
    }

    @Test fun `the token refresh does not share the dispatcher it is waiting behind`() {
        val clients = Network.build(tokens)
        assertNotSame(
            "the refresh must not queue behind the calls that are waiting for it",
            clients.api.dispatcher,
            clients.refresh.dispatcher,
        )
        // No authenticator of its own: a 401 on the refresh itself must not recurse into another
        // refresh. TokenAuthenticator's own retry cap is the main client's guard, not this one's.
        assertSame(Authenticator.NONE, clients.refresh.authenticator)
        // The refresh client still stamps the device headers — for parity with the web twin,
        // which sends clientHeaders() on its own refresh (web/src/lib/api.ts), NOT because the
        // server reads them: /auth/refresh resolves the device from the token's `did` claim and
        // never looks at X-Device-Id. Matched by name because the class is file-private.
        assertTrue(
            clients.refresh.interceptors.map { it::class.java.simpleName }.toString(),
            clients.refresh.interceptors.any { it::class.java.simpleName == "ClientIdInterceptor" },
        )
    }

    /**
     * The regression this task exists to prevent, and the only assertion here that catches it.
     * Two clients that merely EXIST and differ prove nothing: re-wiring the authenticator to
     * `{ apiService(client) }` — or building the refresh service on the main client — puts the
     * refresh straight back on the dispatcher it is waiting behind, and every other test in this
     * file still passes. So follow the wiring all the way through: whatever service the
     * authenticator holds must issue its calls on the refresh client.
     *
     * Reflection because TokenAuthenticator is file-private; `TokenRefreshOwnershipTest` already
     * reaches this same class by name.
     */
    @Test fun `the authenticator refreshes through the refresh client, not the one it is called from`() {
        val clients = Network.build(tokens)
        val auth = clients.api.authenticator
        assertEquals("com.dossiermd.data.TokenAuthenticator", auth.javaClass.name)
        val heldTokens = auth.javaClass.getDeclaredField("tokens").apply { isAccessible = true }.get(auth)
        assertSame(tokens, heldTokens)
        val transport = TokenStore::class.java.getDeclaredField("refreshTransport").apply { isAccessible = true }.get(tokens)
        val refreshService = transport.javaClass.getDeclaredField("service").apply { isAccessible = true }.get(transport) as ApiService
        assertSame(
            "the refresh is issued on the main client — the force-quit wedge is back",
            clients.refresh,
            clientBehind(refreshService),
        )
        assertNotSame(clients.api, clientBehind(refreshService))
    }

    @Test fun repositoryLedRefreshEscapesSaturatedProductionMainDispatcher() {
        val context = RuntimeEnvironment.getApplication()
        val server = okhttp3.mockwebserver.MockWebServer()
        val releaseReads = java.util.concurrent.CountDownLatch(1)
        val refreshEntered = java.util.concurrent.CountDownLatch(1)
        val releaseRefresh = java.util.concurrent.CountDownLatch(1)
        val posts = java.util.concurrent.atomic.AtomicInteger()
        credentialBase = server.url("/").toString()
        val clients = Network.build(tokens, credentialBase)
        val heldReads = java.util.concurrent.CountDownLatch(clients.api.dispatcher.maxRequestsPerHost)
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): okhttp3.mockwebserver.MockResponse {
                if (request.path!!.endsWith("/auth/refresh")) {
                    posts.incrementAndGet()
                    refreshEntered.countDown()
                    check(releaseRefresh.await(10, java.util.concurrent.TimeUnit.SECONDS))
                    return okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                        .setBody("""{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}""")
                }
                if (request.getHeader("Authorization") == "Bearer fresh-access") {
                    return okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                        .setBody("""{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[]}""")
                }
                heldReads.countDown()
                check(releaseReads.await(10, java.util.concurrent.TimeUnit.SECONDS))
                return okhttp3.mockwebserver.MockResponse().setResponseCode(401)
                    .setHeader("Content-Type", "application/json").setBody("{}")
            }
        }
        val repo = DossierMDRepository(clients.service, tokens, com.dossiermd.health.HealthConnectManager(context),
            refreshClients = clients)
        val pool = java.util.concurrent.Executors.newFixedThreadPool(heldReads.count.toInt() + 1)
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        try {
            val reads = List(heldReads.count.toInt()) { pool.submit<Me> { runBlocking { clients.service.me() } } }
            assertTrue(heldReads.await(5, java.util.concurrent.TimeUnit.SECONDS))
            assertEquals(clients.api.dispatcher.maxRequestsPerHost, clients.api.dispatcher.runningCallsCount())
            val restore = pool.submit<DossierMDRepository.RefreshOutcome> { runBlocking { repo.refreshAccess(deadlineMs = 10_000) } }
            // This must arrive BEFORE any occupied main-client slot can be released.
            assertTrue("repository refresh queued behind the reads", refreshEntered.await(5, java.util.concurrent.TimeUnit.SECONDS))
            assertEquals(1, clients.refresh.dispatcher.runningCallsCount())
            assertTrue(clients.api.dispatcher.queuedCalls().none { it.request().url.encodedPath.endsWith("/auth/refresh") })
            releaseReads.countDown()
            releaseRefresh.countDown()
            assertEquals(DossierMDRepository.RefreshOutcome.OK, restore.get(5, java.util.concurrent.TimeUnit.SECONDS))
            reads.forEach { assertEquals("user-1", it.get(5, java.util.concurrent.TimeUnit.SECONDS).id) }
            assertEquals(1, posts.get())
        } finally {
            releaseReads.countDown(); releaseRefresh.countDown()
            clients.api.dispatcher.cancelAll(); clients.refresh.dispatcher.cancelAll()
            pool.shutdownNow()
            server.shutdown()
        }
    }

    /** The other half of the fix: More's own burst is bounded, so it cannot saturate the host
     *  even if this dispatcher is later lowered. Raising one without the other re-opens the wedge. */
    @Test fun `the More fan-out leaves most of the host to the rest of the app`() {
        val d = Network.build(tokens).api.dispatcher
        // Worst case in flight from More: one permit may be held by Dest.History, which fans out
        // three calls inside that single permit — so permits + 2 sockets. One screen's subtitle
        // lines may claim at most half of what the host will carry; the rest of the app (and the
        // read the user is actually waiting on) gets the other half.
        val moreWorstCase = com.dossiermd.ui.MAX_CONCURRENT_SUMMARIES + 2
        assertTrue(
            "More can take $moreWorstCase of maxRequestsPerHost=${d.maxRequestsPerHost}",
            moreWorstCase * 2 <= d.maxRequestsPerHost,
        )
    }

    /** The client a Retrofit-created service actually calls through. The service is a dynamic
     *  proxy whose invocation handler holds the Retrofit instance — found by TYPE, so this does
     *  not depend on the compiler's name for that field. */
    private fun clientBehind(service: ApiService): Call.Factory {
        val handler = Proxy.getInvocationHandler(service)
        val field = handler.javaClass.declaredFields
            .single { Retrofit::class.java.isAssignableFrom(it.type) }
            .apply { isAccessible = true }
        return (field.get(handler) as Retrofit).callFactory()
    }

    /** Guards [clientBehind] itself: a reflection helper that silently stopped finding the real
     *  client would make the wiring test above pass for the wrong reason. */
    @Test fun `the reflection helper really reports the client a service calls through`() {
        val clients = Network.build(tokens)
        assertSame(clients.api, clientBehind(clients.service))
        assertTrue(clientBehind(clients.service) is OkHttpClient)
    }
}
