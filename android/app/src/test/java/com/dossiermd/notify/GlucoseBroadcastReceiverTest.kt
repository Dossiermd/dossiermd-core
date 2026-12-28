package com.dossiermd.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import androidx.work.Configuration
import androidx.work.NetworkType
import androidx.work.WorkInfo
import androidx.work.WorkManager
import com.dossiermd.data.ApiService
import com.dossiermd.data.BUFFER_MAX
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FLUSH_COUNT
import com.dossiermd.data.FLUSH_DEBOUNCE_MS
import com.dossiermd.data.GLUCODATA_ACTION
import com.dossiermd.data.GlucoseReading
import com.dossiermd.data.LoginEndedException
import com.dossiermd.data.MeasurementBatch
import com.dossiermd.data.MeasurementBatchOut
import com.dossiermd.data.MeasurementBatchRejectionOut
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MeasurementRejectionDetail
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
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadow.api.Shadow
import org.robolectric.shadows.ShadowBroadcastPendingResult
import org.robolectric.util.ReflectionHelpers
import org.robolectric.util.ReflectionHelpers.ClassParameter

/**
 * The pushed-glucose path on a device: the receiver, which only stores the reading and asks for a
 * send, and [DossierMDRepository.sendBroadcastGlucose], which [GlucoseFlushWorker] runs. The system
 * ends a broadcast after seconds, so nothing the receiver does may wait for the network. The policy
 * half is pure and lives in `GlucoseBroadcastTest`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class GlucoseBroadcastReceiverTest {
    private lateinit var api: FakeApi
    private lateinit var tokens: TokenStore
    private val sent = mutableListOf<List<MeasurementCreate>>()
    private val ctx: Context get() = ApplicationProvider.getApplicationContext()

    @Before fun setUp() {
        api = FakeApi()
        tokens = TokenStore(ctx)
        WorkManager.initialize(ctx, Configuration.Builder().build())
        runBlocking { armBroadcast(tokens) }
    }

    @After fun close() {
        api.stop()
        // The DataStore is per PROCESS, so a session or a pending buffer left here leaks into
        // every class that runs after this one in the same fork. So is the WorkManager.
        runBlocking {
            tokens.clearCgm()
            tokens.clear()
        }
        WorkManager.getInstance(ctx).cancelAllWork().result.get()
        for (name in listOf("sDelegatedInstance", "sDefaultInstance")) {
            ReflectionHelpers.setStaticField(Class.forName("androidx.work.impl.WorkManagerImpl"), name, null)
        }
    }

    /** A repository whose glucose uploads get [answer]; every other route is the fake API's. */
    private fun repository(answer: suspend (List<MeasurementCreate>) -> MeasurementBatchOut): DossierMDRepository {
        val live = api.service()
        return DossierMDRepository(
            object : ApiService by live {
                override suspend fun batchDevice(familyId: String, body: MeasurementBatch, backgroundWrite: String?): MeasurementBatchOut {
                    sent += body.measurements
                    return answer(body.measurements)
                }
            },
            tokens, HealthConnectManager(ctx),
        )
    }

    private val stores: suspend (List<MeasurementCreate>) -> MeasurementBatchOut =
        { MeasurementBatchOut(emptyList(), skipped_stored = it.size) }

    private fun buffer(count: Int, first: Long = System.currentTimeMillis() - count * 60_000L, app: String? = null) = runBlocking {
        repeat(count) { i ->
            val at = first + i * 60_000L
            tokens.appendCgmBroadcastReading(GlucoseReading(Instant.ofEpochMilli(at), 100.0 + i, app), at)
        }
    }

    private fun waiting() = runBlocking { tokens.cgmBroadcastOutbox(true)!!.second }

    private fun flushJobs() = WorkManager.getInstance(ctx).getWorkInfosForUniqueWork(Reminders.GLUCOSE_FLUSH).get()

    // TWIN: GlucoseObserverTests.testUnreadableOrLockedStartupKeepsPopulatedGlucoseBufferAndAnchor.
    @Test fun unreadableOrLockedStartupKeepsPopulatedGlucoseBuffer() = runBlocking {
        val repo = repository(stores)
        for (unavailable in listOf(true, false)) {
            armBroadcast(tokens)
            buffer(1)
            val before = waiting()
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
                deliverGlucodata(contextWithApp(repo), mgdl = 142, atMillis = System.currentTimeMillis(), what = "an unreadable or locked startup")
                assertTrue(repo.sendBroadcastGlucose())
                assertTrue(sent.isEmpty())
            } finally { tokens.beforeCredentialRead = {} }
            assertEquals(before, waiting())
        }
    }

    @Test
    fun aDueBroadcastAsksForASendAndSendsNothingItself() {
        val context = contextWithApp(repository(stores))
        buffer(3, first = System.currentTimeMillis() - 2 * 60_000L - 1_000L)
        deliverGlucodata(context, mgdl = 142, atMillis = System.currentTimeMillis(), what = "a broadcast")
        assertTrue("a batch opened two minutes ago is not due", flushJobs().isEmpty())

        runBlocking { tokens.restartCgmBroadcastDebounce(System.currentTimeMillis() - FLUSH_DEBOUNCE_MS - 1_000L) }
        repeat(2) { deliverGlucodata(context, mgdl = 143, atMillis = System.currentTimeMillis(), what = "a due broadcast") }

        val job = flushJobs().single()
        assertEquals(NetworkType.CONNECTED, job.constraints.requiredNetworkType)
        assertTrue("the receiver must not touch the network", sent.isEmpty())

        Reminders.cancelCgmSync(ctx)
        assertTrue("signing out cancels the send", flushJobs().all { it.state == WorkInfo.State.CANCELLED })
    }

    @Test
    fun aSlowLinkDrainsAFullBufferInOneRun() = runBlocking {
        // Longer in all than the few seconds a broadcast lives.
        buffer(BUFFER_MAX)
        val expected = waiting().map { iso(it.measuredAt) }
        assertTrue(repository { delay(1_100L); stores(it) }.sendBroadcastGlucose())
        assertEquals(expected, sent.flatten().map { it.measured_at })
        assertTrue(waiting().isEmpty())
        assertNull(tokens.cgmBroadcastDropped())
    }

    @Test
    fun aStalledSendKeepsWhatDidNotArriveAndAsksForAnotherTry() = runBlocking {
        buffer(25)
        val all = waiting()
        val before = System.currentTimeMillis()
        assertFalse(repository { if (sent.size > 1) awaitCancellation(); stores(it) }.sendBroadcastGlucose(1_000L))
        assertEquals("only the slice that arrived leaves the buffer", all.drop(FLUSH_COUNT), waiting())
        val next = tokens.appendCgmBroadcastReading(GlucoseReading(Instant.now(), 143.0), System.currentTimeMillis())
        assertTrue("the failed send must restart the debounce clock", next.since >= before)
    }

    @Test
    fun whatWaitsIsSentAlsoBehindAPullThatGotFurther() = runBlocking {
        // A LibreView pull that got further must not make the phone throw away what waits here.
        tokens.setCgmWatermark(System.currentTimeMillis())
        buffer(3)
        assertTrue(repository(stores).sendBroadcastGlucose())
        assertEquals(3, sent.single().size)
    }

    @Test
    fun aSendLeavesThePullsWatermarkAlone() = runBlocking {
        // It would end the pull's own backfill of the hours before the feed began.
        buffer(3)
        assertTrue(repository(stores).sendBroadcastGlucose())
        assertNull(tokens.cgmWatermark())
    }

    @Test
    fun anAnswerThatStoredNothingKeepsTheBuffer() = runBlocking {
        // The server answers 200 and leaves every row out when the person is not in this family.
        buffer(2)
        assertFalse(repository { rows -> MeasurementBatchOut(emptyList(), skipped_invalid = rows.size) }.sendBroadcastGlucose())
        assertEquals(2, waiting().size)
        assertNull("nothing was synced, so last sync must not move", tokens.cgmLastSync())
    }

    @Test
    fun lostReadingsAreCountedUntilTheNextOutage() = runBlocking {
        val first = System.currentTimeMillis() - 5 * 60 * 60_000L
        buffer(BUFFER_MAX + 2, first)
        assertEquals(2, tokens.cgmBroadcastDropped()!!.count)
        // One reading the server will not take is lost too.
        assertTrue(
            repository { rows ->
                val bad = if (sent.size == 3) listOf(MeasurementBatchRejectionOut(0, MeasurementRejectionDetail("range"))) else emptyList()
                MeasurementBatchOut(emptyList(), skipped_stored = rows.size - bad.size, skipped_invalid = bad.size, rejected = bad)
            }.sendBroadcastGlucose(),
        )
        assertEquals("the count stays after readings go through again", 3, tokens.cgmBroadcastDropped()!!.count)
        buffer(BUFFER_MAX + 1, first + 2 * 60 * 60_000L)
        assertEquals("a new outage starts a new count", 1, tokens.cgmBroadcastDropped()!!.count)
        tokens.setCgmBroadcastTarget(FAMILY_ID, "mem-2")
        assertNull(tokens.cgmBroadcastDropped())
        assertTrue("another person's readings must not be filed to this one", waiting().isEmpty())
    }

    @Test
    fun aReadingAheadOfTheServersClockWaits() = runBlocking {
        buffer(3)
        val all = waiting()
        val repo = repository { rows ->
            if (sent.size > 1) stores(rows)
            else {
                val early = MeasurementRejectionDetail("schema", loc = listOf("measured_at"))
                MeasurementBatchOut(
                    emptyList(), skipped_stored = 2, skipped_invalid = 1, rejected = listOf(MeasurementBatchRejectionOut(2, early)),
                )
            }
        }
        assertFalse(repo.sendBroadcastGlucose())
        assertEquals(all.drop(2), waiting())
        assertNull(tokens.cgmBroadcastDropped())
        assertTrue(repo.sendBroadcastGlucose())
        assertTrue(waiting().isEmpty())
    }

    @Test
    fun readingsFromAClockThatRanFastAreCountedNotSent() = runBlocking {
        buffer(2, first = System.currentTimeMillis() + 60 * 60_000L)
        assertTrue(repository(stores).sendBroadcastGlucose())
        assertTrue(sent.isEmpty())
        assertEquals(2, tokens.cgmBroadcastDropped()!!.count)
        assertNull("nothing was synced", tokens.cgmLastSync())
        // The real readings of those minutes come later, and must not pass for repeats.
        buffer(2, first = System.currentTimeMillis() + 60 * 60_000L)
        assertEquals(2, waiting().size)
    }

    @Test
    fun aMinuteAlreadySentIsNotSentAgainUnderAnotherName() = runBlocking {
        val repo = repository(stores)
        val at = System.currentTimeMillis() - 60_000L
        buffer(1, first = at, app = "Juggluco")
        repo.sendBroadcastGlucose()
        buffer(1, first = at, app = "GlucoDataHandler")
        assertTrue(waiting().isEmpty())
        val next = tokens.appendCgmBroadcastReading(GlucoseReading(Instant.now(), 120.0), at + 60 * 60_000L)
        assertFalse("a repeat must not start the debounce clock", next.flush)
    }

    @Test
    fun aReadingThatRollsOutWhileItIsSentIsNotLost() = runBlocking {
        buffer(BUFFER_MAX, first = System.currentTimeMillis() - 2 * 60 * 60_000L)
        val repo = repository { rows ->
            if (sent.size == 1) tokens.appendCgmBroadcastReading(GlucoseReading(Instant.now(), 180.0), System.currentTimeMillis())
            stores(rows)
        }
        assertTrue(repo.sendBroadcastGlucose())
        assertEquals(BUFFER_MAX + 1, sent.flatten().size)
        assertNull(tokens.cgmBroadcastDropped())
    }

    @Test
    fun changingThePersonDuringASendKeepsTheNewPersonsReadings() = runBlocking {
        val at = System.currentTimeMillis() - 60_000L
        buffer(1, first = at)
        val repo = repository { rows ->
            if (sent.size == 1) {
                tokens.setCgmBroadcastTarget(FAMILY_ID, "mem-2")
                buffer(1, first = at)
            }
            stores(rows)
        }
        assertTrue(repo.sendBroadcastGlucose())
        assertEquals(listOf("mem-1", "mem-2"), sent.flatten().map { it.member_id })
    }

    @Test
    fun theSenderIsNamedUnlessLibreViewFilesToTheSamePerson() = runBlocking {
        val repo = repository(stores)
        buffer(1, app = "Juggluco")
        repo.sendBroadcastGlucose()
        tokens.saveCgmConnection("sealed", null, "mem-1", "patient")
        tokens.setCgmSourceId("src-1")
        buffer(1, first = System.currentTimeMillis() - 5 * 60_000L, app = "Juggluco")
        repo.sendBroadcastGlucose()
        assertEquals(listOf("Juggluco", null), sent.flatten().map { it.source_app })
    }

    @Test
    fun aReadingAppendedDuringASendSurvivesItsClear() = runBlocking {
        // Two senders: the second one's reading is buffered while the first ones are on the wire.
        val late = GlucoseReading(Instant.ofEpochMilli(System.currentTimeMillis() + 60_000L), 180.0)
        buffer(2)
        val repo = repository {
            if (sent.size > 1) throw java.io.IOException("offline")
            tokens.appendCgmBroadcastReading(late, System.currentTimeMillis())
            stores(it)
        }
        assertFalse(repo.sendBroadcastGlucose())
        assertEquals(listOf(late.valueMgdl), waiting().map { it.valueMgdl })
    }

    @Test
    fun aSignOutDuringASendLeavesTheNextPersonsBufferAlone() {
        val repo = repository { rows ->
            kotlin.concurrent.thread {
                runBlocking {
                    tokens.clear()
                    // The next person is set up too, and their own first reading is the same one: a
                    // late clear of what this send took would drop it.
                    armBroadcast(tokens)
                    rows.forEach { tokens.appendCgmBroadcastReading(GlucoseReading(Instant.parse(it.measured_at), 100.0), 0L) }
                }
            }.join()
            stores(rows)
        }
        buffer(2)
        assertThrows(LoginEndedException::class.java) { runBlocking { repo.sendBroadcastGlucose() } }
        assertEquals(1, sent.size)
        assertEquals("the next person's readings were dropped", 2, waiting().size)
        assertNull(runBlocking { tokens.cgmLastSync() })
    }

    private fun iso(at: Instant): String = DateTimeFormatter.ISO_INSTANT.format(at.truncatedTo(ChronoUnit.MINUTES))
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
