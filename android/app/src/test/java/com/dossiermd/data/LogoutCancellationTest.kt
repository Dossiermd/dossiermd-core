package com.dossiermd.data

import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * A sign-out whose coroutine is cancelled during the server revoke still signs out on this device.
 *
 * Sign-out runs in the view model's scope and first spends up to 5 s asking the server to revoke
 * the session. On a stalled link the Activity can finish inside that window, which cancels the
 * scope. The revoke swallowed the cancellation, and the local clear that followed threw on entering
 * its first `withContext`, so the UI showed signed out while the tokens and the offline snapshot
 * survived on disk to the next cold start.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class LogoutCancellationTest {
    @get:Rule val tmp = TemporaryFolder()
    // Nothing is ever enqueued, so MockWebServer's queue dispatcher never answers POST auth/logout.
    private val server = MockWebServer()
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository

    @Before fun setup() {
        OfflineState.markOnline()
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        vault = OfflineVault(tmp.root) { key }.apply { setActiveScope("user-1", "fam-1") }
        repo = DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        server.shutdown()
    }

    @Test fun aSignOutCancelledDuringTheRevokeStillClearsTheDevice() = runBlocking {
        val signingOut = launch(Dispatchers.IO) { repo.logout() }
        delay(500)
        signingOut.cancel()
        withTimeout(10_000) { signingOut.join() }

        assertNull("The tokens survived a cancelled sign-out", repo.tokens.accessToken())
        assertNull("The offline snapshot survived a cancelled sign-out", vault.activeScope())
    }
}
