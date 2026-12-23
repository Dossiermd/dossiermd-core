package com.dossiermd.data

import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.WorkoutRejected
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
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
 * A workout saved on a network that accepts the request and never answers comes back in bounded
 * time, and the NEXT one does not wait at all.
 *
 * `logWorkout` sends through the UNWRAPPED client — no known-offline short-circuit, no fallback —
 * and the send had no deadline of its own, so it ran to OkHttp's socket timeouts behind a finish
 * dialog that cannot be dismissed while it saves. Nothing marked the app offline either, so a second
 * workout on the same dead network paid the full wait again. Bounding it at the UI would miss the
 * GPS route save, the other caller; the bound lives in the capture.
 *
 * The real repository over a real Retrofit client and MockWebServer, in REAL time: the point is that
 * the OkHttp call really is abandoned, and the request count proves the second save never tried.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class WorkoutSendDeadlineTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private lateinit var repo: DossierMDRepository

    @Before fun setup() {
        OfflineState.markOnline()
        val vault = OfflineVault(tmp.root) { key }
        vault.setActiveScope(USER, FAMILY)
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        repo = DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
        // A workout capture belongs to a login; the save refuses without one.
        runBlocking { repo.tokens.save(TokenPair("access-user-1", "refresh-user-1")) }
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        server.shutdown()
    }

    @Test fun aStalledWorkoutSaveIsSavedOnTheDeviceAtTheWriteDeadlineAndTheNextOneDoesNotWait() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))

        // Backstop well under OkHttp's 10 s read timeout, so the old unbounded send fails here
        // instead of eventually being captured by the socket timeout.
        val first = withTimeout(OfflinePolicy.WRITE_DEADLINE_MS + 3_000) {
            repo.logWorkout(FAMILY, workout("Evening strength"), "stalled-workout-key-0001")
        }
        assertEquals(QuickLogOutcome.SAVED_OFFLINE, first)
        assertTrue("an abandoned workout send marks the app known-offline", OfflineState.offline)

        val second = withTimeout(2_000) { repo.logWorkout(FAMILY, workout("Morning run"), "second-workout-key-0002") }

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, second)
        assertEquals("the second save must not try the dead network again", 1, server.requestCount)
        assertEquals(
            listOf("stalled-workout-key-0001", "second-workout-key-0002"),
            OfflineQueue(tmp.root, { key }, USER).snapshot().map { it.idempotencyKey },
        )
    }

    private fun answer(code: Int, contentType: String, body: String) {
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", contentType).setBody(body))
    }

    private suspend fun queuedKeys() = OfflineQueue(tmp.root, { key }, USER).snapshot().map { it.idempotencyKey }

    /**
     * A hotel portal answering the POST with its own sign-in page is "could not reach DossierMD"
     * (`OfflinePolicy.isUnreachable`), exactly as a dropped connection is. It used to fall into
     * `status in 400..499`: the capture was deleted from the queue and the dialog said the server had
     * refused the workout — on every retry, until the portal was cleared.
     */
    @Test fun aCaptivePortalsHtml403SavesTheWorkoutOnTheDevice() = runBlocking {
        answer(403, "text/html", "<html><body>Sign in to Hotel Guest Wi-Fi</body></html>")

        val outcome = repo.logWorkout(FAMILY, workout("Hotel gym"), "portal-workout-key-0001")

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        assertEquals(listOf("portal-workout-key-0001"), queuedKeys())
        assertTrue(OfflineState.offline)
    }

    @Test fun aProxy503SavesTheWorkoutAndMarksTheAppOffline() = runBlocking {
        answer(503, "text/html", "<html><body><h1>503 Service Temporarily Unavailable</h1></body></html>")

        val outcome = repo.logWorkout(FAMILY, workout("Evening strength"), "outage-workout-key-0001")

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        assertEquals(listOf("outage-workout-key-0001"), queuedKeys())
        // As a quick-log does: otherwise the next save pays for the same outage again.
        assertTrue("a server outage marks the app known-offline", OfflineState.offline)
    }

    /** OkHttp follows the portal's redirect, so its sign-in page arrives as a 200:
     *  by status class alone that removed the capture and reported the workout as saved. */
    @Test fun aRedirectToAPortalsHtml200KeepsTheWorkoutOnTheDevice() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(302).setHeader("Location", "/portal/login"))
        answer(200, "text/html", "<html><body>Sign in to Hotel Guest Wi-Fi</body></html>")

        val outcome = repo.logWorkout(FAMILY, workout("Hotel gym"), "redirected-workout-key-0001")

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        assertEquals(listOf("redirected-workout-key-0001"), queuedKeys())
        assertTrue(OfflineState.offline)
    }

    @Test fun theApisOwnJson403StillRefusesTheWorkout() = runBlocking {
        answer(403, "application/json", """{"detail":"You have read-only access to this family"}""")

        val error = runCatching { repo.logWorkout(FAMILY, workout("Evening strength"), "refused-workout-key-0001") }
            .exceptionOrNull()

        assertEquals(403, (error as? WorkoutRejected)?.status)
        assertEquals(emptyList<String>(), queuedKeys())
    }

    private fun workout(title: String) =
        """{"member_id":"mem-1","performed_on":"2026-09-23","title":"$title","exercises":[]}"""

    private companion object {
        const val USER = "user-1"
        const val FAMILY = "fam-workout"
    }
}
