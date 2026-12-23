package com.dossiermd.data

import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import java.lang.reflect.Proxy
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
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
 * A quick-log capture never runs on the caller's dispatcher.
 *
 * `OfflineQueue.enqueue` cannot hop on its own — its monitor forbids a suspension point — and it
 * serialises the WHOLE queue, seals it with AES-GCM (StrongBox where the device has one), fsyncs it
 * and renames it over the old file. `quickLog` never hopped either, and every quick-log editor calls
 * it from the Compose main dispatcher, so the capture ran on the frame that renders "Saved on this
 * device". In airplane mode `KnownOfflineApi` fails the attempt at once, so every tap paid that cost
 * with nothing in front of it, and it grows with the queue.
 *
 * A named single thread stands in for Main. The queue asks for its key on the thread doing the
 * crypto, so that is where the proof is taken; the capture is then read back from DISK with a fresh
 * queue, so "captured" means durable, not merely held in memory.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class QuickLogDispatcherTest {
    @get:Rule val sessionCleanup = com.dossiermd.ui.SessionHarnessCleanupRule()
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    // Identity, not name: coroutine debug mode renames a thread while a coroutine runs on it.
    private val keyThreads = CopyOnWriteArrayList<Thread>()
    private lateinit var callerThread: Thread
    private val caller = Executors.newSingleThreadExecutor { Thread(it, CALLER).also { t -> callerThread = t } }
        .asCoroutineDispatcher()
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository

    private val reading = MeasurementCreate(
        member_id = "mem-1",
        metric_type = "weight",
        value = 71.2,
        unit = "kg",
        measured_at = "2026-09-23T08:00:00Z",
    )

    @Before fun setup() {
        OfflineState.markOnline()
        // Every seal's key fetch — the vault data key's since F1; the Keystore-key provider now
        // runs only for the one unwrap/mint, so it would see just the first operation.
        vault = OfflineVault(tmp.root) { key }.also { it.dataKey.onUse = { keyThreads += Thread.currentThread() } }
        vault.setActiveScope(USER, FAMILY)
        repo = repositoryOver(
            Retrofit.Builder()
                .baseUrl(server.url("/"))
                .addConverterFactory(GsonConverterFactory.create(AppGson))
                .build()
                .create(ApiService::class.java),
        )
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        caller.close()
        server.shutdown()
    }

    private fun repositoryOver(service: ApiService): DossierMDRepository {
        val ctx = RuntimeEnvironment.getApplication()
        val tokens = TokenStore(ctx, apiBase = { server.url("/").toString() })
        com.dossiermd.ui.runSessionIo { tokens.save(TokenPair("access", "refresh")) }
        return DossierMDRepository(service, tokens, HealthConnectManager(ctx), vault = vault)
            .also { com.dossiermd.ui.SessionHarnessCleanupRule.own(it) }
    }

    private fun assertCapturedOffTheCallersThread(): OfflineQueue.PendingWrite {
        val onDisk = runBlocking { OfflineQueue(tmp.root, { key }, USER).snapshot() }
        assertEquals("exactly one captured write on disk", 1, onDisk.size)
        assertTrue("the capture never sealed the queue", keyThreads.isNotEmpty())
        assertTrue(
            "the queue was sealed on the caller's thread: ${keyThreads.map { it.name }}",
            keyThreads.none { it === callerThread },
        )
        return onDisk.single()
    }

    @Test fun anAirplaneModeCaptureSealsTheQueueOffTheCallersThread() {
        // Known-offline: KnownOfflineApi fails the attempt at once, resuming on the caller's dispatcher.
        OfflineState.markOffline(1L)

        val outcome = runBlocking(caller) { repo.logMeasurement(FAMILY, reading, confirmOffline = false) }

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        assertCapturedOffTheCallersThread()
        assertEquals("known-offline never reaches the network", 0, server.requestCount)
    }

    @Test fun aSuspendedSenderCannotPostponeTheDurableLocalResult() {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))
        val before = System.nanoTime()
        val outcome = runBlocking(caller) { repo.logMeasurement(FAMILY, reading, confirmOffline = false) }
        val elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - before)
        assertTrue("capture waited $elapsedMs ms for the sender", elapsedMs < 1000)
        assertEquals(QuickLogOutcome.CAPTURED, outcome)
        assertCapturedOffTheCallersThread()
    }

    @Test fun aProxy503CaptureSealsTheQueueOffTheCallersThread() {
        server.enqueue(MockResponse().setResponseCode(503).setHeader("Content-Type", "text/html").setBody("<html>503</html>"))

        val outcome = runBlocking(caller) { repo.logMeasurement(FAMILY, reading, confirmOffline = false) }

        assertEquals("the local result precedes the proxy's verdict", QuickLogOutcome.CAPTURED, outcome)
        assertCapturedOffTheCallersThread()
    }

    /**
     * The composition that launched the write is disposed while the request is in flight — a tab
     * switch, a rotation. The capture must still land AND must still be off the caller's thread, and
     * those two pull against each other: a plain `withContext(Dispatchers.IO)` throws on entry from a
     * coroutine that is already cancelled, which would lose exactly the write this branch exists for.
     */
    @Test fun aDisposedCompositionStillCapturesTheWrite() {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))

        val sentKey = runBlocking {
            val write = launch(caller) { repo.logMeasurement(FAMILY, reading, confirmOffline = false) }
            val sent = server.takeRequest(5, TimeUnit.SECONDS)
            assertNotNull("the write never reached the server", sent)
            write.cancelAndJoin()
            sent!!.getHeader("Idempotency-Key")
        }

        assertEquals("captured under the key the attempt carried", sentKey, assertCapturedOffTheCallersThread().idempotencyKey)
    }

    /**
     * The attempt FAILS in the same turn the composition is disposed. A failure is delivered even to a
     * cancelled coroutine, so this lands in the ordinary could-not-reach branch — not the
     * cancellation branch — already cancelled. Before the capture hopped threads, the blocking enqueue
     * simply completed there; a hop that checks for cancellation on entry would drop the reading.
     */
    @Test fun aWriteThatFailsAsItsCompositionIsDisposedIsStillCaptured() {
        lateinit var write: Job
        val unexpected = Proxy.newProxyInstance(
            ApiService::class.java.classLoader,
            arrayOf(ApiService::class.java),
        ) { _, method, _ -> throw UnsupportedOperationException("unexpected call: ${method.name}") } as ApiService
        val failing = repositoryOver(object : ApiService by unexpected {
            override suspend fun createMeasurement(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.MeasurementCreateReceipt {
                write.cancel()
                throw java.net.ConnectException("Failed to connect to dossiermd")
            }
        })

        runBlocking {
            write = launch(caller, start = CoroutineStart.LAZY) { failing.logMeasurement(FAMILY, reading, confirmOffline = false) }
            write.start()
            write.join()
        }

        assertEquals("measurement", assertCapturedOffTheCallersThread().kind)
        // Capture-first returns before the repository sender's verdict. Disposal cannot prevent
        // either durable capture or the independent sender from marking the outage.
        runBlocking { kotlinx.coroutines.withTimeout(5_000) { while (!OfflineState.offline) kotlinx.coroutines.delay(10) } }
        assertTrue("a captured write marks the app offline even as its screen goes away", OfflineState.offline)
    }

    private companion object {
        const val USER = "user-1"
        const val FAMILY = "fam-dispatch"
        const val CALLER = "caller-main"
    }
}
