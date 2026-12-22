package com.dossiermd.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.data.ApiService
import com.dossiermd.data.BUFFER_MAX
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FLUSH_DEBOUNCE_MS
import com.dossiermd.data.GLUCODATA_ACTION
import com.dossiermd.data.GlucoseReading
import com.dossiermd.data.MeasurementBatch
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.realApp
import java.time.Instant
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadow.api.Shadow
import org.robolectric.shadows.ShadowBroadcastPendingResult
import org.robolectric.util.ReflectionHelpers
import org.robolectric.util.ReflectionHelpers.ClassParameter

/**
 * The pushed-glucose receiver on a network that never answers, or barely does.
 *
 * `GlucoseBroadcastReceiver` holds a `goAsync()` PendingResult across its flush POST. A broadcast
 * the process never finishes is a background broadcast ANR — Android kills the process and
 * records it in Play vitals — and the sender (GlucoDataHandler / Juggluco) keeps broadcasting
 * every minute, so on a network that associates but never routes each one queued behind the last.
 * The policy half of this path is pure and lives in `GlucoseBroadcastTest`; this is the device
 * half, run under Robolectric.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class GlucoseBroadcastReceiverTest {
    private lateinit var api: FakeApi
    private val batchCalls = AtomicInteger()

    @After fun close() {
        if (!this::api.isInitialized) return
        api.stop()
        // The DataStore is per PROCESS, so a session or a pending buffer left here leaks into
        // every class that runs after this one in the same fork.
        runBlocking {
            val tokens = TokenStore(ApplicationProvider.getApplicationContext<android.app.Application>())
            tokens.clearCgm()
            tokens.clear()
        }
    }

    /** A repository whose measurement batch never answers — not an error, not a timeout, just
     *  nothing, the way a DNS black hole or a trickling proxy behaves. Every other route is the
     *  fake API's. */
    private fun stalledRepository(): DossierMDRepository {
        val ctx: Context = ApplicationProvider.getApplicationContext()
        val live = api.service()
        val stalled = object : ApiService by live {
            override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                batchCalls.incrementAndGet()
                awaitCancellation()
            }
        }
        return DossierMDRepository(stalled, TokenStore(ctx), HealthConnectManager(ctx))
    }

    /**
     * A repository on a link that is slow but still delivering: the batch POST takes [msPerReading]
     * for every reading it carries, as a request and its echoed rows do on one bar of signal. Only
     * a POST that runs to the end reaches [posted] — one cut off by the deadline never arrived.
     */
    private fun slowLinkRepository(msPerReading: Long, posted: MutableSet<String>): DossierMDRepository {
        val ctx: Context = ApplicationProvider.getApplicationContext()
        val live = api.service()
        val slow = object : ApiService by live {
            override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                batchCalls.incrementAndGet()
                delay(body.measurements.size * msPerReading)
                posted += body.measurements.mapNotNull { it.measured_at }
                return emptyList()
            }
        }
        return DossierMDRepository(slow, TokenStore(ctx), HealthConnectManager(ctx))
    }

    // TWIN: GlucoseObserverTests.testUnreadableOrLockedStartupKeepsPopulatedGlucoseBufferAndAnchor.
    @Test fun unreadableOrLockedStartupKeepsPopulatedGlucoseBufferAndWatermark() = runBlocking {
        api = FakeApi()
        val repo = stalledRepository()
        val tokens = repo.tokens
        for (unavailable in listOf(true, false)) {
            armBroadcast(tokens)
            val at = System.currentTimeMillis() - 60_000L
            val reading = GlucoseReading(Instant.ofEpochMilli(at), 110.0)
            val before = tokens.appendCgmBroadcastReading(reading, at)
            tokens.setCgmWatermark(at - 60_000L)
            if (unavailable) {
                tokens.beforeCredentialRead = { throw java.io.IOException("fixture") }
                assertTrue(tokens.loadFlags() is com.dossiermd.data.CredentialLoadState.Unavailable)
            } else {
                val plaintext = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
                tokens.enablePinLock(com.dossiermd.data.PinLock.seal("246813", plaintext.toByteArray()), com.dossiermd.data.PinLock.sealFillerDuress())
                tokens.clearMemory()
                assertTrue(tokens.loadFlags() is com.dossiermd.data.CredentialLoadState.Locked)
            }
            try {
                deliverGlucodata(contextWithApp(repo), mgdl = 142, atMillis = at + 60_000L, what = "an unreadable or locked startup")
                assertEquals(0, batchCalls.get())
            } finally { tokens.beforeCredentialRead = {} }
            assertEquals(at - 60_000L, tokens.cgmWatermark())
            // A probe appends one tail; every previously buffered reading must still precede it.
            val after = tokens.appendCgmBroadcastReading(reading, at + 1)
            assertEquals(before.pending, after.pending.dropLast(1))
            assertEquals(before.since, after.since)
        }
    }

    @Test
    fun aStalledFlushReleasesTheBroadcastAndKeepsTheBuffer() {
        api = FakeApi()
        val repo = stalledRepository()
        val tokens = repo.tokens
        runBlocking {
            armBroadcast(tokens)
            // Nine readings already waiting in a batch opened six minutes ago: the next broadcast
            // is due on count AND on age, so this case holds under any batching rule.
            val opened = System.currentTimeMillis() - 6 * 60_000L
            repeat(9) { i ->
                val at = opened + i * 30_000L
                tokens.appendCgmBroadcastReading(GlucoseReading(Instant.ofEpochMilli(at), 110.0 + i), at)
            }
        }

        val sentAt = System.currentTimeMillis()
        // The broadcast must be released inside the quick-log write budget (plus slack for a
        // loaded CI box), not held for as long as the network cares to stall.
        deliverGlucodata(contextWithApp(repo), mgdl = 142, atMillis = sentAt, what = "a stalled flush")
        assertEquals("the flush must actually have been attempted", 1, batchCalls.get())

        // A stalled flush is a FAILED flush: the readings stay, and the debounce clock restarts
        // so the next broadcast does not immediately try again.
        val after = runBlocking {
            tokens.appendCgmBroadcastReading(
                GlucoseReading(Instant.ofEpochMilli(sentAt + 1), 143.0),
                System.currentTimeMillis(),
            )
        }
        assertEquals("the ten unsent readings must be kept, plus this one", 11, after.pending.size)
        assertTrue("the failed flush must restart the debounce clock", after.since >= sentAt)
    }

    @Test
    fun aSlowLinkStillDrainsAFullBufferOverSuccessiveFlushes() {
        // The link after an outage: one bar, every exchange slow, but everything sent arrives.
        // At 130 ms a reading a full buffer needs ~7.8 s in ONE POST — past the write deadline
        // every time, so a flush that sends the whole buffer is cut off on every attempt and never
        // drains it, while the feed keeps pushing the oldest readings out of the 60-reading cap:
        // the deadline turned "slow" into "never". Ten readings take 1.3 s.
        api = FakeApi()
        val posted: MutableSet<String> = ConcurrentHashMap.newKeySet()
        val repo = slowLinkRepository(msPerReading = 130L, posted = posted)
        val tokens = repo.tokens
        val context = contextWithApp(repo)
        // One reading a minute, oldest first; the buffer holds all but the one the next broadcast
        // brings, so nothing has rolled out of it yet.
        val first = System.currentTimeMillis() - 70 * 60_000L
        fun minute(i: Int) = first + i * 60_000L
        val expected = mutableSetOf<String>()
        runBlocking {
            armBroadcast(tokens)
            for (i in 0 until BUFFER_MAX - 1) {
                tokens.appendCgmBroadcastReading(GlucoseReading(Instant.ofEpochMilli(minute(i)), 100.0 + i), minute(i))
                expected += iso(minute(i))
            }
        }

        var flushes = 0
        while (flushes < 4 && !posted.containsAll(expected)) {
            if (flushes > 0) runBlocking {
                // The debounce the cut-off flush restarted has run out — five minutes, compressed.
                tokens.restartCgmBroadcastDebounce(System.currentTimeMillis() - FLUSH_DEBOUNCE_MS - 1_000L)
            }
            val at = minute(BUFFER_MAX - 1 + flushes)
            expected += iso(at)
            deliverGlucodata(context, mgdl = 150 + flushes, atMillis = at, what = "a slow flush")
            flushes++
        }

        assertTrue(
            "after $flushes flushes only ${expected.count { it in posted }} of ${expected.size} " +
                "buffered readings reached the server — the buffer never drains on a slow link",
            posted.containsAll(expected),
        )
        val probe = runBlocking {
            tokens.appendCgmBroadcastReading(GlucoseReading(Instant.now(), 120.0), System.currentTimeMillis())
        }
        assertEquals("a drained buffer is cleared", 1, probe.pending.size)
    }

    @Test
    fun aReadingAppendedDuringAFlushSurvivesItsClear() {
        // Two senders (GlucoDataHandler AND Juggluco): the second one's reading is buffered while
        // the first one's flush is on the wire. The flush succeeding must clear only what it sent.
        api = FakeApi()
        val ctx: Context = ApplicationProvider.getApplicationContext()
        val tokens = TokenStore(ctx)
        val overlapping = GlucoseReading(Instant.ofEpochMilli(System.currentTimeMillis() + 1), 180.0)
        val live = api.service()
        val appendsMidFlush = object : ApiService by live {
            override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                if (batchCalls.getAndIncrement() == 0) {
                    tokens.appendCgmBroadcastReading(overlapping, System.currentTimeMillis())
                }
                return emptyList()
            }
        }
        val repo = DossierMDRepository(appendsMidFlush, tokens, HealthConnectManager(ctx))
        runBlocking {
            armBroadcast(tokens)
            val opened = System.currentTimeMillis() - 6 * 60_000L
            repeat(9) { i ->
                val at = opened + i * 30_000L
                tokens.appendCgmBroadcastReading(GlucoseReading(Instant.ofEpochMilli(at), 110.0 + i), at)
            }
        }

        deliverGlucodata(contextWithApp(repo), mgdl = 142, atMillis = System.currentTimeMillis(), what = "a flush")
        assertEquals("the flush must actually have been sent", 1, batchCalls.get())

        val probe = runBlocking {
            tokens.appendCgmBroadcastReading(GlucoseReading(Instant.now().plusSeconds(1), 120.0), System.currentTimeMillis())
        }
        assertEquals(
            "the reading appended during the flush must survive its clear",
            listOf(overlapping.measuredAt.toEpochMilli() to overlapping.valueMgdl),
            probe.pending.dropLast(1).map { it.measuredAt.toEpochMilli() to it.valueMgdl },
        )
    }

    @Test
    fun aSignOutDuringAFlushLeavesTheNextPersonsBufferAlone() {
        api = FakeApi()
        val ctx: Context = ApplicationProvider.getApplicationContext()
        val tokens = TokenStore(ctx)
        val at = System.currentTimeMillis()
        val live = api.service()
        val signsOut = object : ApiService by live {
            override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                if (batchCalls.getAndIncrement() == 0) kotlin.concurrent.thread {
                    runBlocking {
                        tokens.clear()
                        // The next person is set up too, and their own first reading is the same
                        // one: a late clear of what this flush sent would drop it.
                        armBroadcast(tokens)
                        body.measurements.forEach {
                            val taken = Instant.parse(it.measured_at)
                            tokens.appendCgmBroadcastReading(GlucoseReading(taken, 142.0), at)
                        }
                    }
                }.join()
                return emptyList()
            }
        }
        val repo = DossierMDRepository(signsOut, tokens, HealthConnectManager(ctx))
        runBlocking {
            armBroadcast(tokens)
            val opened = at - 6 * 60_000L
            tokens.appendCgmBroadcastReading(GlucoseReading(Instant.ofEpochMilli(opened), 110.0), opened)
        }

        deliverGlucodata(contextWithApp(repo), mgdl = 142, atMillis = at, what = "a flush")

        assertEquals("the flush must actually have been sent", 1, batchCalls.get())
        runBlocking {
            assertNull("the next person got a watermark", tokens.cgmWatermark())
            assertNull(tokens.cgmLastSync())
            val probe = tokens.appendCgmBroadcastReading(GlucoseReading(Instant.now(), 120.0), at)
            assertEquals("the next person's readings were dropped", 3, probe.pending.size)
        }
    }

    @Test
    fun anAlreadyDeliveredSliceDoesNotMoveLastSync() {
        // A flush cut off after its first slice landed: the retry's first slice filters to nothing
        // under the watermark (no request), then the next slice fails. Nothing was synced, so the
        // "last sync" the Integrations card shows must not move.
        api = FakeApi()
        val ctx: Context = ApplicationProvider.getApplicationContext()
        val live = api.service()
        val failing = object : ApiService by live {
            override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                batchCalls.incrementAndGet()
                throw java.io.IOException("offline")
            }
        }
        val repo = DossierMDRepository(failing, TokenStore(ctx), HealthConnectManager(ctx))
        val tokens = repo.tokens
        val first = System.currentTimeMillis() - 20 * 60_000L
        fun minute(i: Int) = first + i * 60_000L
        runBlocking {
            armBroadcast(tokens)
            for (i in 0..10) {
                tokens.appendCgmBroadcastReading(GlucoseReading(Instant.ofEpochMilli(minute(i)), 100.0 + i), minute(i))
            }
            // The first ten readings — the whole first slice — already reached the server.
            tokens.setCgmWatermark(minute(9))
        }

        deliverGlucodata(contextWithApp(repo), mgdl = 150, atMillis = System.currentTimeMillis(), what = "a retry")

        assertEquals("only the undelivered slice makes a request", 1, batchCalls.get())
        assertNull("nothing was synced, so last sync must not move", runBlocking { tokens.cgmLastSync() })
    }

    private fun iso(millis: Long): String =
        DateTimeFormatter.ISO_INSTANT.format(Instant.ofEpochMilli(millis).truncatedTo(ChronoUnit.MINUTES))
}

/** Signed in, opted in, filing against a known person and a known source — so a flush goes
 *  straight to the batch POST — with no watermark or buffer left over from an earlier test. */
internal suspend fun armBroadcast(tokens: TokenStore) {
    tokens.clearCgm()
    tokens.save(TokenPair("access", "refresh"))
    tokens.setCgmBroadcastEnabled(true)
    tokens.setCgmBroadcastTarget(FAMILY_ID, "mem-1")
    tokens.setCgmSourceId("src-1")
}

/** The receiver resolves its repository off `applicationContext`, so hand it one that has it. */
internal fun contextWithApp(repo: DossierMDRepository): Context {
    val app = realApp(repo)
    return object : ContextWrapper(ApplicationProvider.getApplicationContext<android.app.Application>()) {
        override fun getApplicationContext(): Context = app
    }
}

/**
 * Deliver one `glucodata.Minute` broadcast the way the system does and wait for the receiver to
 * RELEASE it — the budget is the write deadline plus slack for a loaded CI box.
 *
 * Calling `onReceive` directly has no broadcast behind it, so `goAsync()` would hand back null:
 * this attaches the PendingResult the system would. Reflective throughout: Robolectric's factory
 * is package-private, and the future's declared type is Guava's, which is not a declared test
 * dependency — so it is held as a plain `Future`.
 */
internal fun deliverGlucodata(context: Context, mgdl: Int, atMillis: Long, what: String) {
    val receiver = GlucoseBroadcastReceiver()
    val pending = ReflectionHelpers.callStaticMethod<BroadcastReceiver.PendingResult>(
        ShadowBroadcastPendingResult::class.java,
        "create",
        ClassParameter.from(Int::class.javaPrimitiveType!!, 0),
        ClassParameter.from(String::class.java, null),
        ClassParameter.from(android.os.Bundle::class.java, null),
        ClassParameter.from(Boolean::class.javaPrimitiveType!!, false),
    )
    ReflectionHelpers.callInstanceMethod<Void>(
        BroadcastReceiver::class.java,
        receiver,
        "setPendingResult",
        ClassParameter.from(BroadcastReceiver.PendingResult::class.java, pending),
    )
    val released: Future<*> = ReflectionHelpers.callInstanceMethod(Shadow.extract<Any>(pending), "getFuture")
    receiver.onReceive(
        context,
        Intent(GLUCODATA_ACTION).apply {
            putExtra("glucodata.Minute.mgdl", mgdl)
            putExtra("glucodata.Minute.Time", atMillis)
        },
    )
    val budget = OfflinePolicy.WRITE_DEADLINE_MS + 4_000L
    try {
        released.get(budget, TimeUnit.MILLISECONDS)
    } catch (e: TimeoutException) {
        fail("the receiver still held its goAsync() broadcast ${budget}ms after $what began")
    }
}
