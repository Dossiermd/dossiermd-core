package com.dossiermd

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.offline.KnownOfflineApi
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.OfflineState
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * Which HTTP answers mean "we could not reach DossierMD" for the vault read fallback
 * (`OfflinePolicy.isUnreachable`).
 *
 * The fallback used to be gated on exception TYPE — `catch (e: IOException)` — and
 * `retrofit2.HttpException` is a RuntimeException. So a proxy's 502 while the server restarted,
 * or a captive portal's HTML 403, skipped the snapshot sitting on disk, never raised the offline
 * banner, and the screen showed a failed read instead of the user's saved data.
 *
 * Driven through the production composition (`OfflineFallbackApi(KnownOfflineApi.wrap(retrofit))`,
 * exactly what `DossierMDRepository.api` is) over a real Retrofit client, because the thing being
 * pinned is what Retrofit actually raises for each answer — including the response's own
 * `Content-Type`, which is how an appliance is told apart from our API.
 */
class OfflineFallbackUnreachableTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val vault by lazy { OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") } }

    @Before fun online() = OfflineState.markOnline()

    @After fun tearDown() {
        OfflineState.markOnline()
        server.shutdown()
    }

    private fun api(): ApiService = OfflineFallbackApi(
        KnownOfflineApi.wrap(
            Retrofit.Builder()
                .baseUrl(server.url("/"))
                .addConverterFactory(GsonConverterFactory.create(AppGson))
                .build()
                .create(ApiService::class.java),
        ),
        vault,
    )

    private fun answer(code: Int, contentType: String, body: String) {
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", contentType).setBody(body))
    }

    private fun savedRoster() {
        vault.setActiveScope("u", "f")
        vault.write("u", "f", VaultDatasets.MEMBERS, """[{"id":"m1","display_name":"Saved person","is_self":true}]""")
    }

    @Test
    fun `a proxy 502 during a server restart answers from the snapshot and marks the app offline`() = runBlocking {
        savedRoster()
        answer(502, "text/html", "<html><body><h1>502 Bad Gateway</h1></body></html>")

        assertEquals(listOf("m1"), api().members("f").map { it.id })
        assertTrue("a server outage must raise the offline banner", OfflineState.offline)
    }

    @Test
    fun `the server's own 503 answers from the snapshot too`() = runBlocking {
        savedRoster()
        answer(503, "application/json", """{"detail":"Service Unavailable"}""")

        assertEquals(listOf("m1"), api().members("f").map { it.id })
        assertTrue(OfflineState.offline)
    }

    @Test
    fun `a captive portal's HTML 403 answers from the snapshot instead of surfacing as an error`() = runBlocking {
        savedRoster()
        answer(403, "text/html", "<html><body>Sign in to Hospital Guest Wi-Fi</body></html>")

        assertEquals(listOf("m1"), api().members("f").map { it.id })
        assertTrue(OfflineState.offline)
    }

    @Test
    fun `a reverse-proxy auth gate's HTML 401 answers from the snapshot`() = runBlocking {
        savedRoster()
        answer(401, "text/html; charset=utf-8", "<html><body>Authelia — please log in</body></html>")

        assertEquals(listOf("m1"), api().members("f").map { it.id })
        assertTrue(OfflineState.offline)
    }

    @Test
    fun `a 422 still surfaces - it is DossierMD answering, not an outage`() {
        savedRoster()
        answer(422, "application/json", """{"detail":[{"msg":"bad"}]}""")

        val error = assertThrows(HttpException::class.java) { runBlocking { api().members("f") } }
        assertEquals(422, error.code())
        assertFalse("a validation error must never be masked by stale data", OfflineState.offline)
    }

    @Test
    fun `the API's own JSON 401 and 403 still surface and never read as offline`() {
        savedRoster()
        for (code in listOf(401, 403)) {
            answer(code, "application/json", """{"detail":"Not authenticated"}""")
            val error = assertThrows(HttpException::class.java) { runBlocking { api().members("f") } }
            assertEquals(code, error.code())
            assertFalse("HTTP $code from our API must surface, not be masked", OfflineState.offline)
        }
    }

    @Test
    fun `a 5xx with no snapshot still surfaces the HTTP error it was`() {
        // No saved copy to answer with: the caller gets the real failure, exactly as before.
        answer(503, "text/html", "<html>503</html>")

        val error = assertThrows(HttpException::class.java) { runBlocking { api().members("f") } }
        assertEquals(503, error.code())
        assertFalse(OfflineState.offline)
    }
}
