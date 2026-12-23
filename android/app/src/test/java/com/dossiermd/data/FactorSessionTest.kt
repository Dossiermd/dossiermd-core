package com.dossiermd.data

import com.dossiermd.health.HealthConnectManager
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * A factor change's nested replacement session publishes through the same
 * credential-change fence as a password change. TWIN: iOS FactorSessionTests.swift; web
 * api.test.ts "factor changes publish the nested session".
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FactorSessionTest {
    private lateinit var tokens: TokenStore
    private val servers = mutableListOf<MockWebServer>()

    @Before fun setup() {
        tokens = TokenStore(RuntimeEnvironment.getApplication(), apiBase = { NativeRefreshFixtures.BASE })
        runBlocking { tokens.clear() }
    }

    @After fun teardown() { servers.forEach { it.shutdown() } }

    private val replacement = """{"access_token":"factor-access","refresh_token":"${NativeRefreshFixtures.R1}","token_type":"bearer",""" +
        """"session_id":"${NativeRefreshFixtures.OTHER_SID}","refresh_generation":0,""" +
        """"session_expires_at":"${NativeRefreshFixtures.ABSOLUTE}","idle_expires_at":"${NativeRefreshFixtures.IDLE}","transport":"native"}"""

    /** A repository over a server that answers [path] with [code]/[body] once [release] opens. */
    private fun repository(path: String, code: Int, body: String, release: CountDownLatch? = null,
        arrived: CountDownLatch? = null): Pair<DossierMDRepository, MockWebServer> {
        val server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    check(request.path == path) { "unexpected ${request.path}" }
                    arrived?.countDown()
                    release?.let { check(it.await(10, TimeUnit.SECONDS)) }
                    return MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)
                }
            }
        }
        servers += server
        val api = Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson)).build()
            .create(ApiService::class.java)
        return DossierMDRepository(api, tokens, HealthConnectManager(RuntimeEnvironment.getApplication())) to server
    }

    @Test fun enablePublishesTheNestedSessionBeforeReturningCodesAndGeneration() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val signedIn = requireNotNull(tokens.refreshOwner()).generation
        val (repo, server) = repository("/auth/2fa/enable", 200,
            """{"recovery_codes":["rc-one"],"recovery_generation":"g2","session":$replacement}""")
        val out = repo.twofaEnable(TwoFAEnableRequest("123456", "pw"))!!
        assertEquals(listOf("rc-one"), out.recovery_codes)
        assertEquals("g2", out.recovery_generation)
        val owner = requireNotNull(tokens.refreshOwner())
        assertEquals("the same login goes on", signedIn, owner.generation)
        assertEquals(NativeRefreshFixtures.OTHER_SID, owner.sessionId)
        assertEquals(0L, owner.refreshGeneration)
        assertEquals("factor-access", tokens.accessBlocking())
        assertEquals(1, server.requestCount)
        assertEquals("TwoFAEnableResponse([redacted])", out.toString())
    }

    @Test fun anOpaqueLoginNeverAcceptsASessionlessAnswer() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val before = requireNotNull(tokens.refreshOwner())
        val (repo, server) = repository("/auth/2fa/enable", 200, """{"recovery_codes":["rc-one"],"recovery_generation":"g2"}""")
        val failure = runCatching { repo.twofaEnable(TwoFAEnableRequest("123456", "pw")) }.exceptionOrNull()
        assertTrue("got $failure", failure is java.io.IOException)
        assertEquals(before.sessionId, tokens.refreshOwner()?.sessionId)
        assertEquals(before.refreshGeneration, tokens.refreshOwner()?.refreshGeneration)
        assertEquals("not retried", 1, server.requestCount)
    }

    @Test fun aLegacyLoginAcceptsAPrepareServersSessionlessAnswers() = runBlocking {
        tokens.save(NativeRefreshFixtures.legacyPair())
        val (enableRepo, _) = repository("/auth/2fa/enable", 200, """{"recovery_codes":["rc-one"],"recovery_generation":"g2"}""")
        assertEquals("g2", enableRepo.twofaEnable(TwoFAEnableRequest("123456", "pw"))!!.recovery_generation)
        val (disableRepo, _) = repository("/auth/2fa/disable", 204, "")
        disableRepo.twofaDisable(TwoFACodeRequest("123456", current_password = "pw"))
        assertEquals("fictional.legacy.refresh", tokens.refreshBlocking())
    }

    /** A prepare server's first enable ends every session and answers a plain JWT pair as
     *  `session`; a legacy login publishes it through the fence and goes on with it. */
    @Test fun aLegacyLoginPublishesAPrepareServersPlainPairOnEnable() = runBlocking {
        tokens.save(NativeRefreshFixtures.legacyPair())
        val signedIn = requireNotNull(tokens.refreshOwner()).generation
        val (repo, server) = repository("/auth/2fa/enable", 200,
            """{"recovery_codes":["rc-one"],"recovery_generation":"g2",""" +
                """"session":{"access_token":"prepare-access","refresh_token":"prepare.legacy.refresh","token_type":"bearer"}}""")
        assertEquals("g2", repo.twofaEnable(TwoFAEnableRequest("123456", "pw"))!!.recovery_generation)
        val owner = requireNotNull(tokens.refreshOwner())
        assertEquals("the same login goes on", signedIn, owner.generation)
        assertNull(owner.sessionId)
        assertEquals("prepare-access", tokens.accessBlocking())
        assertEquals("prepare.legacy.refresh", tokens.refreshBlocking())
        assertEquals("not retried", 1, server.requestCount)
    }

    @Test fun disablePublishesItsReplacementAndAnOpaque204IsOutcomeUnknown() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val (repo, _) = repository("/auth/2fa/disable", 200, """{"session":$replacement}""")
        repo.twofaDisable(TwoFACodeRequest("123456", current_password = "pw"))
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        val (again, _) = repository("/auth/2fa/disable", 204, "")
        val failure = runCatching { again.twofaDisable(TwoFACodeRequest("123456", current_password = "pw")) }.exceptionOrNull()
        assertTrue("got $failure", failure is java.io.IOException)
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
    }

    /** The fence defers a refusal that lands while the change is on the wire; the published
     *  replacement makes it stale, so the vault-wiping cleanup never runs. */
    @Test fun aLoginThatEndsDuringAChangeIsNeverToldItSucceeded() {
        runBlocking { tokens.save(NativeRefreshFixtures.pair()) }
        val arrived = CountDownLatch(1)
        val release = CountDownLatch(1)
        val (repo, _) = repository("/auth/2fa/enable", 200,
            """{"recovery_codes":["rc-one"],"recovery_generation":"g2","session":$replacement}""", release, arrived)
        val pool = Executors.newSingleThreadExecutor()
        try {
            val change = pool.submit<Result<TwoFAEnableResponse?>> {
                runCatching { runBlocking { repo.twofaEnable(TwoFAEnableRequest("123456", "pw")) } }
            }
            assertTrue(arrived.await(10, TimeUnit.SECONDS))
            runBlocking { tokens.clear() }
            release.countDown()
            assertTrue(change.get(10, TimeUnit.SECONDS).exceptionOrNull() is java.io.IOException)
            assertNull("the ended login's replacement was stored", tokens.refreshOwner())
        } finally {
            release.countDown()
            pool.shutdownNow()
        }
    }

    @Test fun aRefusedRefreshDuringAFactorChangeDoesNotSignOut() {
        runBlocking { tokens.save(NativeRefreshFixtures.pair()) }
        val owner = requireNotNull(tokens.refreshOwner())
        var cleaned: RefreshRefusal? = null
        NativeRefreshFixtures.observeRefusal(tokens) { cleaned = it }
        val arrived = CountDownLatch(1)
        val release = CountDownLatch(1)
        val (repo, _) = repository("/auth/2fa/enable", 200,
            """{"recovery_codes":["rc-one"],"recovery_generation":"g2","session":$replacement}""", release, arrived)
        val pool = Executors.newSingleThreadExecutor()
        try {
            val change = pool.submit<Result<TwoFAEnableResponse>> {
                runCatching { runBlocking { repo.twofaEnable(TwoFAEnableRequest("123456", "pw"))!! } }
            }
            assertTrue(arrived.await(10, TimeUnit.SECONDS))
            // Another request's refresh is refused as revoked while the change is open.
            assertTrue(tokens.holdRefreshRefusal(owner, RefreshRefusal.REVOKED))
            assertNull(cleaned)
            release.countDown()
            assertEquals("g2", change.get(10, TimeUnit.SECONDS).getOrThrow().recovery_generation)
            assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
            assertNull("the deferred refusal ran after the replacement published", cleaned)
            assertFalse(tokens.isCurrentRejection())
        } finally {
            release.countDown()
            pool.shutdownNow()
        }
    }
}
