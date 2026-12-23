package com.dossiermd.data

import com.dossiermd.health.HealthConnectManager
import com.dossiermd.data.offline.OfflinePolicy
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.*
import org.junit.Test
import org.junit.Rule
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class AuthRefreshCooldownTest {
    @get:Rule val tmp = TemporaryFolder()
    @Test fun twentyWaitersShare429AndExpiryAllowsOneMoreFlight() = cooldown(429, 120)
    @Test fun twentyWaitersShareStructured503AndExpiryAllowsOneMoreFlight() = cooldown(503, 5)

    private fun cooldown(status: Int, seconds: Long) {
        val context = RuntimeEnvironment.getApplication()
        var now = 1_000.0
        val server = MockWebServer()
        val tokens = TokenStore(context, apiBase = { server.url("/").toString() }, retryClock = { now })
        val posts = AtomicInteger()
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                assertTrue(request.path!!.endsWith("auth/refresh"))
                posts.incrementAndGet(); entered.countDown()
                check(release.await(10, TimeUnit.SECONDS))
                return MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json")
                    .setHeader("Retry-After", seconds.toString()).setBody(if (status == 503)
                        """{"detail":{"code":"security_store_unavailable"}}""" else "{}")
            }
        }
        val service = Retrofit.Builder().baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
        val repo = DossierMDRepository(service, tokens, HealthConnectManager(context),
            refreshClients = Network.build(tokens, server.url("/").toString()))
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val owner = tokens.refreshOwner()!!
        val vaultKey = javax.crypto.spec.SecretKeySpec(ByteArray(32) { (it * 7).toByte() }, "AES")
        val vault = com.dossiermd.data.offline.OfflineVault(tmp.root) { vaultKey }
        val pending = com.dossiermd.data.offline.OfflineQueue.PendingWrite(
            idempotencyKey = "key-1-aaaaaaaa", kind = "measurement", familyId = "family-1", pathSuffix = "measurements",
            bodyJson = """{"member_id":"m1","metric_type":"weight","value":1}""", capturedAtEpochMs = 1_000L,
        )
        runBlocking { vault.queue("user-1").enqueue(pending) }
        var wiped = false
        com.dossiermd.data.NativeRefreshFixtures.observeRefusal(tokens) { wiped = true; vault.wipeAll() }
        val pool = Executors.newFixedThreadPool(20)
        try {
            val start = CountDownLatch(1)
            val results = List(20) { pool.submit<Throwable?> {
                start.await()
                runCatching { tokens.refreshSession(owner) }.exceptionOrNull()
            } }
            start.countDown()
            assertTrue(entered.await(5, TimeUnit.SECONDS))
            release.countDown()
            val failures = results.map { it.get(10, TimeUnit.SECONDS) }
            assertEquals(1, posts.get())
            for (failure in failures) {
                assertTrue(failure is RefreshDeferredIOException)
                assertEquals(1_000.0 + seconds, (failure as RefreshDeferredIOException).retry.deadlineEpochSeconds, 0.0)
                assertNull(failure.cause)
                assertTrue(OfflinePolicy.isUnreachable(failure))
            }
            repeat(20) { assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, runBlocking { repo.refreshAccess() }) }
            assertEquals(1, posts.get())
            assertEquals(owner, tokens.refreshOwner())
            assertFalse(wiped)
            assertEquals(listOf(pending), runBlocking { vault.queue("user-1").snapshot() })
            now += seconds
            assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, runBlocking { repo.refreshAccess() })
            assertEquals(2, posts.get())
            assertEquals(owner, tokens.refreshOwner())
        } finally {
            release.countDown(); pool.shutdownNow()
            runBlocking { tokens.clear() }; server.shutdown()
        }
    }

    @Test fun delayedPriorOwnerWaitCannotPoisonReplacementAndCredentialPublicationClearsWait() {
        val context = RuntimeEnvironment.getApplication()
        val server = MockWebServer()
        val tokens = TokenStore(context, apiBase = { server.url("/").toString() }, retryClock = { 1_000.0 })
        server.enqueue(MockResponse().setResponseCode(429).setHeadersDelay(200, TimeUnit.MILLISECONDS)
            .setHeader("Retry-After", "120").setHeader("Content-Type", "application/json").setBody("{}"))
        val service = Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson))
            .build().create(ApiService::class.java)
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        Network.build(tokens, server.url("/").toString())
        val old = tokens.refreshOwner()!!
        val pool = Executors.newSingleThreadExecutor()
        try {
            val delayed = pool.submit<Throwable?> { runCatching { tokens.refreshSession(old) }.exceptionOrNull() }
            assertNotNull(server.takeRequest(5, TimeUnit.SECONDS))
            runBlocking { tokens.save(TokenPair("new-access", "new-refresh")) }
            delayed.get(5, TimeUnit.SECONDS)
            val replacement = tokens.refreshOwner()!!
            assertNull(tokens.activeRefreshRetry(replacement))
            assertEquals("new-refresh", tokens.refreshBlocking())
            server.enqueue(MockResponse().setResponseCode(429).setHeader("Retry-After", "120")
                .setHeader("Content-Type", "application/json").setBody("{}"))
            assertTrue(runCatching { tokens.refreshSession(replacement) }.exceptionOrNull() is RefreshDeferredIOException)
            assertNotNull(tokens.activeRefreshRetry(replacement))
            // TWIN: ApiServiceAuthTests.testCredentialPublicationClearsPriorOwnersRefreshCooldown.
            tokens.beginCredentialChange(replacement)
            var published = false
            try {
                published = runBlocking { tokens.publishCredentialPair(replacement, TokenPair("changed-access", "changed-refresh")) }
                assertTrue("credential replacement must publish through its fence", published)
            } finally {
                tokens.endCredentialChange(replacement, published)
            }
            assertEquals("changed-access", tokens.accessBlocking())
            assertEquals("changed-refresh", tokens.refreshBlocking())
            assertNull(tokens.activeRefreshRetry(tokens.refreshOwner()!!))
            assertEquals(replacement.generation, tokens.refreshOwner()!!.generation)
        } finally {
            pool.shutdownNow(); runBlocking { tokens.clear() }; server.shutdown()
        }
    }

    @Test fun delayedOldOwner429ReadFailsOfflineWithoutExposingTheOriginal401() {
        val context = RuntimeEnvironment.getApplication()
        val server = MockWebServer()
        val tokens = TokenStore(context, apiBase = { server.url("/").toString() })
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                if (request.path!!.endsWith("auth/refresh")) {
                    entered.countDown(); check(release.await(5, TimeUnit.SECONDS))
                    return MockResponse().setResponseCode(429).setHeader("Retry-After", "120")
                        .setHeader("Content-Type", "application/json").setBody("{}")
                }
                return MockResponse().setResponseCode(401).setHeader("Content-Type", "application/json")
                    .setBody("""{"detail":"access expired"}""")
            }
        }
        val auth = Network.build(tokens, server.url("/").toString()).api.authenticator
        val client = okhttp3.OkHttpClient.Builder().authenticator(auth).addInterceptor { chain ->
            chain.proceed(chain.request().newBuilder().header("Authorization", "Bearer old-access").build())
        }.build()
        val api = Retrofit.Builder().baseUrl(server.url("/")).client(client).addConverterFactory(GsonConverterFactory.create(AppGson))
            .build().create(ApiService::class.java)
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val pool = Executors.newSingleThreadExecutor()
        try {
            val read = pool.submit<Throwable?> { runCatching { runBlocking { api.me() } }.exceptionOrNull() }
            assertTrue(entered.await(5, TimeUnit.SECONDS))
            runBlocking { tokens.save(TokenPair("new-access", "new-refresh")) }
            release.countDown()
            val failure = read.get(5, TimeUnit.SECONDS)
            assertTrue(failure is java.io.IOException)
            assertTrue(OfflinePolicy.isUnreachable(failure))
            assertFalse(OfflinePolicy.isSessionRejected(failure))
            assertNull(authRetry(failure!!, System.currentTimeMillis() / 1_000.0))
            assertEquals("new-refresh", tokens.refreshBlocking())
            assertNull(tokens.activeRefreshRetry(tokens.refreshOwner()!!))
        } finally {
            release.countDown(); pool.shutdownNow(); runBlocking { tokens.clear() }; server.shutdown()
        }
    }

    @Test fun repositoryAndAuthenticatorJoinTheSameRefreshPostAndAWaiterTimeoutDoesNotCancelIt() {
        val context = RuntimeEnvironment.getApplication()
        val server = MockWebServer()
        val tokens = TokenStore(context, apiBase = { server.url("/").toString() })
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val posts = AtomicInteger()
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                posts.incrementAndGet(); entered.countDown(); check(release.await(10, TimeUnit.SECONDS))
                return MockResponse().setHeader("Content-Type", "application/json")
                    .setBody("""{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}""")
            }
        }
        val service = Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson))
            .build().create(ApiService::class.java)
        val repo = DossierMDRepository(service, tokens, HealthConnectManager(context),
            refreshClients = Network.build(tokens, server.url("/").toString()))
        runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
        val authenticator = Network.build(tokens, server.url("/").toString()).api.authenticator
        val response = okhttp3.Response.Builder().request(okhttp3.Request.Builder().url("https://example.test/me")
            .header("Authorization", "Bearer old-access").build()).protocol(okhttp3.Protocol.HTTP_1_1).code(401).message("Unauthorized").build()
        val pool = Executors.newFixedThreadPool(2)
        try {
            val read = pool.submit<okhttp3.Request?> { authenticator.authenticate(null, response) }
            assertTrue(entered.await(5, TimeUnit.SECONDS))
            assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, runBlocking { repo.refreshAccess(deadlineMs = 100) })
            val unlock = pool.submit<DossierMDRepository.RefreshOutcome> { runBlocking { repo.refreshAccess() } }
            release.countDown()
            assertEquals("Bearer fresh-access", read.get(5, TimeUnit.SECONDS)!!.header("Authorization"))
            assertEquals(DossierMDRepository.RefreshOutcome.OK, unlock.get(5, TimeUnit.SECONDS))
            assertEquals(1, posts.get())
        } finally {
            release.countDown(); pool.shutdownNow(); runBlocking { tokens.clear() }; server.shutdown()
        }
    }

    @Test fun repositoryPublicationHandoffIsConsumedOnce() {
        publicationHandoff(credentialFence = false)
    }

    @Test fun credentialChangeCannotReuseAnEarlierRefreshPublication() {
        publicationHandoff(credentialFence = true)
    }

    private fun publicationHandoff(credentialFence: Boolean) {
        val context = RuntimeEnvironment.getApplication()
        val server = MockWebServer()
        val tokens = TokenStore(context, apiBase = { server.url("/").toString() })
        val clients = Network.build(tokens, server.url("/").toString())
        val repo = DossierMDRepository(clients.service, tokens, HealthConnectManager(context), refreshClients = clients)
        val posts = AtomicInteger()
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                val number = posts.incrementAndGet()
                return MockResponse().setHeader("Content-Type", "application/json")
                    .setBody("""{"access_token":"fresh-$number-access","refresh_token":"fresh-$number-refresh","token_type":"bearer"}""")
            }
        }
        try {
            runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
            tokens.refreshSession(tokens.refreshOwner()!!)
            val published = tokens.refreshOwner()!!
            if (credentialFence) {
                tokens.beginCredentialChange(published)
                tokens.endCredentialChange(published, published = false)
            } else {
                assertEquals(DossierMDRepository.RefreshOutcome.OK, runBlocking { repo.refreshAccess() })
                assertEquals(1, posts.get())
            }
            // The second restore (or first after the credential-change fence) must POST.
            assertEquals(DossierMDRepository.RefreshOutcome.OK, runBlocking { repo.refreshAccess() })
            assertEquals(2, posts.get())
            assertEquals("fresh-2-access", tokens.accessBlocking())
        } finally {
            runBlocking { tokens.clear() }; server.shutdown()
        }
    }

    @Test fun repositoryReusesPublishedAccessButANew401AndANewLoginRefreshAgain() {
        val context = RuntimeEnvironment.getApplication()
        val server = MockWebServer()
        val tokens = TokenStore(context, apiBase = { server.url("/").toString() })
        val posts = AtomicInteger()
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                assertTrue(request.path!!.endsWith("auth/refresh"))
                val number = posts.incrementAndGet()
                return MockResponse().setHeader("Content-Type", "application/json")
                    .setBody("""{"access_token":"fresh-$number-access","refresh_token":"fresh-$number-refresh","token_type":"bearer"}""")
            }
        }
        val service = Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson))
            .build().create(ApiService::class.java)
        val repo = DossierMDRepository(service, tokens, HealthConnectManager(context),
            refreshClients = Network.build(tokens, server.url("/").toString()))
        val authenticator = Network.build(tokens, server.url("/").toString()).api.authenticator
        try {
            runBlocking { tokens.save(TokenPair("old-access", "old-refresh")) }
            tokens.refreshSession(tokens.refreshOwner()!!)
            // The unlock reaches its owner read AFTER the shared POST has already published.
            assertEquals(DossierMDRepository.RefreshOutcome.OK, runBlocking { repo.refreshAccess() })
            assertEquals(1, posts.get())
            val response = okhttp3.Response.Builder().request(okhttp3.Request.Builder().url("https://example.test/me")
                .header("Authorization", "Bearer fresh-1-access").build()).protocol(okhttp3.Protocol.HTTP_1_1)
                .code(401).message("Unauthorized").build()
            assertEquals("Bearer fresh-2-access", authenticator.authenticate(null, response)!!.header("Authorization"))
            assertEquals(DossierMDRepository.RefreshOutcome.OK, runBlocking { repo.refreshAccess() })
            assertEquals(2, posts.get())
            // Even identical credentials in a new login cannot inherit the old publication.
            runBlocking { tokens.save(TokenPair("fresh-2-access", "fresh-2-refresh")) }
            assertEquals(DossierMDRepository.RefreshOutcome.OK, runBlocking { repo.refreshAccess() })
            assertEquals(3, posts.get())
        } finally {
            runBlocking { tokens.clear() }; server.shutdown()
        }
    }
}
