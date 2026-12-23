package com.dossiermd.data

import com.dossiermd.health.HealthConnectManager
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * A 200 that is JSON but not a token pair, e.g. a gateway's `{"status":"maintenance"}` in front of
 * a self-hosted server, on the unlock path (`DossierMDRepository.refreshAccess`).
 *
 * The real Retrofit + Gson converter is used over MockWebServer, because that is where the
 * premise lives: the converter does not fail on such an answer. It hands back a TokenPair whose
 * non-null fields are null. `TokenStore.saveRefreshed` used to publish that, and DataStore removes
 * a key set to null, so both tokens were deleted with no rejection anywhere. The next cold start
 * then found no session and wiped the offline vault and the unsent queue. The authenticator half
 * of this is pinned in `TokenRefreshOwnershipTest`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class RefreshAnswerWithoutTokensTest {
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

    @Test fun aGatewaysTokenlessAnswerOnUnlockReadsAsOfflineAndKeepsTheSession() {
        server.enqueue(
            MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json")
                .setBody("""{"status":"maintenance"}"""),
        )
        val outcome = runBlocking { repo.refreshAccess() }
        assertEquals("a tokenless 200 deleted the refresh token", "refresh", runBlocking { repo.tokens.refreshToken() })
        assertEquals("access", runBlocking { repo.tokens.accessToken() })
        assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, outcome)
    }
}
