package com.dossiermd.data

import com.dossiermd.health.HealthConnectManager
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * Only DossierMD may end a DossierMD session — the repository half of that rule
 * (`DossierMDRepository.refreshAccess`).
 *
 * `REJECTED` is not a label: the unlock and recovery paths act on it by clearing the tokens, and
 * the rejection cleanup then wipes the offline vault AND the un-replayed write queue. It used to be
 * decided on status code alone, so a CDN/WAF block page, an nginx `deny` or a self-hosted
 * reverse-proxy auth gate (oauth2-proxy, Authelia) answering the refresh POST with an HTML 401/403
 * signed the user out and destroyed every entry they had logged offline. Our API always answers an
 * error as JSON, so only a JSON 401/403 ([com.dossiermd.data.offline.OfflinePolicy.isApiRejection])
 * is DossierMD saying no.
 *
 * The HTTP answers are served by MockWebServer here rather than through `FakeApi`, which stamps
 * every response `application/json` and so could never produce an appliance's HTML.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class RefreshAccessRejectionTest {
    private val server = MockWebServer()
    private lateinit var repo: DossierMDRepository

    @Before fun setup() {
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        val tokens = TokenStore(ctx, apiBase = { server.url("/").toString() })
        repo = DossierMDRepository(service, tokens, HealthConnectManager(ctx),
            refreshClients = Network.build(tokens, server.url("/").toString()))
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        server.shutdown()
    }

    private fun refreshAnswers(code: Int, contentType: String, body: String): DossierMDRepository.RefreshOutcome {
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", contentType).setBody(body))
        return runBlocking { repo.refreshAccess() }
    }

    // TWIN: RefreshAccessTests.testRefreshRevalidatesAnUnreadableCredentialOwner.
    @Test fun refreshRevalidatesAnUnreadableCredentialOwner() {
        for (refreshOnly in listOf(false, true)) {
            runBlocking {
                val pair = TokenPair("access", "refresh")
                if (refreshOnly) NativeRefreshFixtures.saveRefreshOnly(repo.tokens, pair)
                else repo.tokens.save(pair)
            }
            val owner = repo.tokens.refreshOwner()
            val requests = server.requestCount
            repo.tokens.beforeCredentialRead = { throw java.io.IOException("fixture") }
            assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, runBlocking { repo.refreshAccess() })
            assertEquals(requests, server.requestCount)
            repo.tokens.beforeCredentialRead = {}
            assertEquals(
                DossierMDRepository.RefreshOutcome.OK,
                refreshAnswers(200, "application/json", """{"access_token":"fresh-access","refresh_token":"fresh-refresh"}"""),
            )
            assertEquals(requests + 1, server.requestCount)
            assertEquals(owner?.generation, repo.tokens.refreshOwner()?.generation)
            assertEquals("fresh-refresh", repo.tokens.refreshBlocking())
        }
    }

    @Test fun anHtml403OnRefreshDoesNotEndTheSession() {
        assertEquals(
            DossierMDRepository.RefreshOutcome.OFFLINE,
            refreshAnswers(403, "text/html", "<html><body><h1>403 Forbidden</h1>nginx</body></html>"),
        )
    }

    @Test fun anHtml401FromAReverseProxyAuthGateDoesNotEndTheSession() {
        assertEquals(
            DossierMDRepository.RefreshOutcome.OFFLINE,
            refreshAnswers(401, "text/html; charset=utf-8", "<html><body>Authelia — please log in</body></html>"),
        )
    }

    @Test fun theApisOwnJson401IsARejection() {
        assertEquals(
            DossierMDRepository.RefreshOutcome.REJECTED,
            refreshAnswers(401, "application/json", """{"detail":"Invalid refresh token"}"""),
        )
    }

    @Test fun theApisOwnJson403IsARejection() {
        assertEquals(
            DossierMDRepository.RefreshOutcome.REJECTED,
            refreshAnswers(403, "application/json", """{"detail":"Account disabled"}"""),
        )
    }

    /** The refusal reason reaches the unlock and recovery paths: `refresh_expired` is
     *  EXPIRED, which A2b uses to keep the vault and queue. Until then both callers treat it
     *  exactly like REJECTED. */
    @Test fun anExpiredRefreshIsExpiredNotRejected() {
        assertEquals(
            DossierMDRepository.RefreshOutcome.EXPIRED,
            refreshAnswers(401, "application/json", """{"detail":{"code":"refresh_expired","message":"Session expired"}}"""),
        )
    }

    /** Revocation is checked before expiry on the server, so a revoked token that has also expired
     *  answers `revoked`, and that must stay a full rejection. */
    @Test fun aRevokedExpiredTokenIsRejected() {
        assertEquals(
            DossierMDRepository.RefreshOutcome.REJECTED,
            refreshAnswers(401, "application/json", """{"detail":{"code":"revoked","message":"Session revoked"}}"""),
        )
    }

    @Test fun aServerOutageIsOffline() {
        assertEquals(
            DossierMDRepository.RefreshOutcome.OFFLINE,
            refreshAnswers(503, "text/html", "<html>503 Service Unavailable</html>"),
        )
    }

    @Test fun refreshRefusalDuringPasswordChangeWaitsForTheReplacementPair() = runBlocking {
        val owner = repo.tokens.refreshOwner()!!
        repo.tokens.beginCredentialChange(owner)
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE,
            refreshAnswers(401, "application/json", """{"detail":{"code":"revoked"}}"""))
        assertEquals("refresh", repo.tokens.refreshBlocking())
        assertTrue(repo.tokens.publishCredentialPair(owner, TokenPair("changed-access", "changed-refresh")))
        repo.tokens.endCredentialChange(owner, published = true)
        assertEquals("changed-refresh", repo.tokens.refreshBlocking())
    }

    @Test fun refreshRefusalDuringFailedPasswordChangeIsAppliedOnlyAfterTheFenceCloses() {
        val owner = repo.tokens.refreshOwner()!!
        repo.tokens.beginCredentialChange(owner)
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE,
            refreshAnswers(401, "application/json", """{"detail":{"code":"revoked"}}"""))
        assertEquals("refresh", repo.tokens.refreshBlocking())
        repo.tokens.endCredentialChange(owner, published = false)
        assertNull(repo.tokens.refreshBlocking())
    }
}
