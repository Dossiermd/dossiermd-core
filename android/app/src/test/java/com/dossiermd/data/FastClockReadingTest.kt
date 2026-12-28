package com.dossiermd.data

import com.dossiermd.MutableRetryClock
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.drainOfflineQueue
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.serverDetail
import com.google.gson.JsonParser
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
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
 * A reading taken now on a phone whose clock runs fast is saved with its time put right; a time the
 * person typed is never changed. Twin of iOS `FastClockReadingTests`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FastClockReadingTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    /** The phone runs one hour ahead of DossierMD. */
    private val real = Instant.parse("2026-10-16T12:00:00Z")
    private val clock = MutableRetryClock(wall = real.plusSeconds(3_600).toEpochMilli())
    private lateinit var repo: DossierMDRepository
    /** Idempotency key and `measured_at` of every reading sent, in order. */
    private val sent = CopyOnWriteArrayList<Pair<String, String>>()
    /** What DossierMD's clock says; null answers 503, as in an outage. */
    @Volatile private var serverNow: Instant? = real
    @Volatile private var refusal = """{"detail":[{"loc":["body","measured_at"],"msg":"Value error, measured_at cannot be in the future"}]}"""
    @Volatile private var refusalType = "application/json"
    @Volatile private var failAfterRefusal = false
    @Volatile private var keyGone = false
    @Volatile private var onRefusal: () -> Unit = {}

    @Before fun setup() {
        OfflineState.markOnline()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val key = request.getHeader("Idempotency-Key") ?: return MockResponse().setResponseCode(503)
                val measured = JsonParser.parseString(request.body.readUtf8()).asJsonObject["measured_at"].asString
                sent += key to measured
                val now = serverNow ?: return MockResponse().setResponseCode(503)
                val answer = MockResponse().setHeader("Date", java.time.format.DateTimeFormatter.RFC_1123_DATE_TIME.format(now.atOffset(java.time.ZoneOffset.UTC)))
                if (Instant.parse(measured) > now.plusSeconds(300)) {
                    if (failAfterRefusal) serverNow = null
                    onRefusal()
                    return answer.setResponseCode(422).setHeader("Content-Type", refusalType).setBody(refusal)
                }
                return answer.setResponseCode(201).setHeader("Content-Type", "application/json").setBody("""{"id":"row-1"}""")
            }
        }
        repo = repository()
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        server.shutdown()
    }

    /** A new one over the same folder is the app after a restart. */
    private fun repository(): DossierMDRepository {
        val vault = OfflineVault(tmp.root, { if (keyGone) throw IllegalStateException("No key") else SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
        vault.setActiveScope("user-1", FAMILY)
        val service = Retrofit.Builder().baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        return DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
    }

    private fun body(measuredAt: Instant) =
        MeasurementCreate(member_id = "mem-1", metric_type = "weight", value = 71.2, unit = "kg", measured_at = measuredAt.toString())

    /** A reading waiting in the queue, taken [formOpenMs] before it was captured. */
    private fun waiting(takenNow: Boolean = true, formOpenMs: Long = 0) = OfflineQueue.PendingWrite(
        "k-1", "measurement", FAMILY, "measurements", AppGson.toJson(body(Instant.ofEpochMilli(clock.wall - formOpenMs))), clock.wall, takenNow = takenNow)

    private fun pass(ms: Long) { clock.wall += ms; clock.mono += ms; serverNow = serverNow?.plusMillis(ms) }

    private suspend fun stored() = repo.offlineQueue()!!.projectionSnapshot().single()

    private suspend fun save(takenNow: Boolean) {
        repo.logMeasurement(FAMILY, body(Instant.ofEpochMilli(clock.wall)), confirmOffline = false, takenNow = takenNow)
        withTimeout(30_000) { while (stored().willReplay) delay(10) }
    }

    @Test fun aReadingTakenNowIsSentOnceMoreWithItsTimePutRight() = runBlocking {
        save(takenNow = true)

        assertEquals(listOf(real.plusSeconds(3_600).toString(), real.toString()), sent.map { it.second })
        assertEquals("the same reading, so the same key", 1, sent.map { it.first }.distinct().size)
        assertEquals("row-1", stored().confirmedId)
    }

    // --- a log that belongs to a day (water, a self-rated scale) ---

    /** [zone]: the account's. The phone says 13:00Z, DossierMD 12:00Z. */
    private suspend fun saveDayLog(zone: String) {
        repo.logMeasurement(FAMILY, body(Instant.ofEpochMilli(clock.wall)), confirmOffline = false, dayLogZone = java.time.ZoneId.of(zone))
        withTimeout(30_000) { while (stored().willReplay) delay(10) }
    }

    @Test fun aDayLogIsSentOnceMoreAtDossierMDsTime() = runBlocking {
        saveDayLog("Europe/London")

        assertEquals(listOf(real.plusSeconds(3_600).toString(), real.toString()), sent.map { it.second })
        assertEquals(1, sent.map { it.first }.distinct().size)
        assertEquals("row-1", stored().confirmedId)
    }

    @Test fun aDayThatHasNotBegunYetIsRefused() = runBlocking {
        saveDayLog("Asia/Magadan") // 23:00 on the 16th by DossierMD, 00:00 on the 17th by the phone

        assertEquals(1, sent.size)
        assertEquals(422, stored().failureStatus)
    }

    @Test fun aDayLogKeepsItsCorrectedTimeThroughALostAnswerAndARestart() = runBlocking {
        failAfterRefusal = true
        val dayStart = Instant.parse("2026-10-15T23:00:00Z").toEpochMilli()
        repo.offlineQueue()!!.enqueue(waiting(takenNow = false).copy(dayStartMs = dayStart))
        repo = repository()
        drainOfflineQueue(repo) { error("Unexpected refusal") }

        serverNow = real
        pass(30 * 60_000)
        repo = repository()
        drainOfflineQueue(repo) { error("Unexpected refusal") }

        assertEquals(setOf(real.toString()), sent.drop(1).map { it.second }.toSet())
        assertEquals("row-1", stored().confirmedId)
    }

    @Test fun aTypedTimeIsNeverChanged() = runBlocking {
        save(takenNow = false)

        assertEquals(listOf(real.plusSeconds(3_600).toString()), sent.map { it.second })
        assertEquals(422, stored().failureStatus)
        assertNull(stored().timePutRight)
        assertEquals("This time is in the future. Check the date and time set on this device.", serverDetail(stored().failureBody.orEmpty()))
    }

    @Test fun aReadingThatWaitedKeepsTheTimeItWasTakenNotTheTimeItWasSent() = runBlocking {
        repo.offlineQueue()!!.enqueue(waiting(formOpenMs = 60_000))
        pass(20 * 60_000)

        drainOfflineQueue(repo) { error("Unexpected refusal") }

        assertEquals(real.minusSeconds(60).toString(), sent.last().second)
        assertEquals(2, sent.size)
        assertEquals("row-1", stored().confirmedId)
    }

    @Test fun aClockPutRightWhileTheReadingWaitedDoesNotMoveIt() = runBlocking {
        repo.offlineQueue()!!.enqueue(waiting())
        pass(20 * 60_000)
        clock.wall -= 3_600_000

        drainOfflineQueue(repo) { error("Unexpected refusal") }

        assertEquals(real.toString(), sent.last().second)
    }

    @Test fun aReadingWhoseAgeIsNotKnownIsNotGuessed() = runBlocking {
        repo.offlineQueue()!!.enqueue(waiting())
        // The clock was put right while the app was closed: nothing counted the time in between.
        clock.wall -= 3_600_000; clock.mono = 5
        repo = repository()

        drainOfflineQueue(repo) {}

        assertEquals(1, sent.size)
        assertEquals(422, stored().failureStatus)
    }

    @Test fun aClockMovedAheadWhileTheReadingWaitedDoesNotMoveIt() = runBlocking {
        repo.offlineQueue()!!.enqueue(waiting())
        pass(10 * 60_000)
        clock.wall += 3_600_000

        drainOfflineQueue(repo) { error("Unexpected refusal") }

        assertEquals(real.toString(), sent.last().second)
    }

    @Test fun aReadingThatWaitedThroughAnAppRestartKeepsTheTimeItWasTaken() = runBlocking {
        repo.offlineQueue()!!.enqueue(waiting())
        pass(20 * 60_000)
        repo = repository()

        drainOfflineQueue(repo) { error("Unexpected refusal") }

        assertEquals(real.toString(), sent.last().second)
        assertEquals("row-1", stored().confirmedId)
    }

    @Test fun aClockPartlySetBackWhileTheAppWasClosedIsNotGuessed() = runBlocking {
        repo.offlineQueue()!!.enqueue(waiting())
        // Later than the capture, so the wall clock alone looks right, but 30 minutes are missing.
        pass(40 * 60_000)
        clock.wall -= 30 * 60_000; clock.mono = 5
        repo = repository()

        drainOfflineQueue(repo) {}

        assertEquals(1, sent.size)
        assertEquals(422, stored().failureStatus)
    }

    @Test fun aCorrectedTimeThatCantBeStoredLeavesTheRefusalStanding() = runBlocking {
        val entry = waiting()
        val queue = repo.offlineQueue()!!
        queue.enqueue(entry); queue.prepareForSend(entry.idempotencyKey, clock.wall)
        keyGone = true; queue.dataKey.drop()

        val answer = com.dossiermd.data.offline.sendReplayPuttingTimeRight(repo.rawApi, queue, entry) { true }

        assertEquals(422, answer.code())
        assertEquals(1, sent.size)
    }

    @Test fun anAnswerReadLongAfterItWasSentIsNotGuessed() = runBlocking {
        onRefusal = { clock.wall += 20 * 60_000; clock.mono += 20 * 60_000 }
        repo.offlineQueue()!!.enqueue(waiting())

        drainOfflineQueue(repo) {}

        assertEquals(1, sent.size)
        assertEquals(422, stored().failureStatus)
    }

    @Test fun aClockSetBackBeforeTheReadingWasCapturedIsNotGuessed() = runBlocking {
        repo.offlineQueue()!!.enqueue(waiting(formOpenMs = -1_800_000))

        drainOfflineQueue(repo) {}

        assertEquals(1, sent.size)
        assertEquals(422, stored().failureStatus)
    }

    @Test fun anAppLockWhileTheAnswerIsOnItsWaySendsNothingMore() = runBlocking {
        val entry = waiting()
        val queue = repo.offlineQueue()!!
        queue.enqueue(entry); queue.prepareForSend(entry.idempotencyKey, clock.wall)

        val answer = com.dossiermd.data.offline.sendReplayPuttingTimeRight(repo.rawApi, queue, entry) { false }

        assertEquals(422, answer.code())
        assertEquals(1, sent.size)
        assertNull(stored().timePutRight)
    }

    @Test fun everyLaterSendCarriesTheSameCorrectedTime() = runBlocking {
        failAfterRefusal = true
        repo.offlineQueue()!!.enqueue(waiting())
        drainOfflineQueue(repo) { error("Unexpected refusal") }
        assertEquals(real.toString(), stored().timePutRight)

        serverNow = real
        pass(30 * 60_000)
        repo = repository()
        drainOfflineQueue(repo) { error("Unexpected refusal") }

        assertTrue(sent.size >= 3)
        assertEquals(setOf(real.toString()), sent.drop(1).map { it.second }.toSet())
        assertEquals("row-1", stored().confirmedId)
    }

    @Test fun onlyDossierMDsOwnRefusalOfTheTimePutsItRight() = runBlocking {
        refusal = """{"detail":[{"loc":["body","value"],"msg":"too high"}]}"""
        repo.offlineQueue()!!.enqueue(waiting())
        drainOfflineQueue(repo) {}
        assertEquals(1, sent.size)
        assertNull(stored().timePutRight)
    }

    @Test fun aPageFromSomethingInBetweenPutsNothingRight() = runBlocking {
        refusalType = "text/html"
        repo.offlineQueue()!!.enqueue(waiting())
        drainOfflineQueue(repo) { error("Unexpected refusal") }
        assertEquals(1, sent.size)
        assertNull(stored().timePutRight)
        assertTrue(stored().willReplay)
    }

    private companion object { const val FAMILY = "fam-1" }
}
