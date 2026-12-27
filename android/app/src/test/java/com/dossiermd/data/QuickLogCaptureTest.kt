package com.dossiermd.data

import android.annotation.SuppressLint
import androidx.work.Configuration
import androidx.work.impl.WorkManagerImpl
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.drainOfflineQueue
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.launch
import kotlinx.coroutines.cancel
import com.dossiermd.ui.runSessionIo
import com.dossiermd.ui.stopSessionWorkers
import java.util.concurrent.TimeUnit
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.android.util.concurrent.PausedExecutorService
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * A quick-log write that could not reach DossierMD is captured, whatever shape that failure took
 * (`OfflinePolicy.isUnreachable`).
 *
 * The capture used to be `catch (e: IOException)`, and `retrofit2.HttpException` is a
 * RuntimeException — so a reading logged while a proxy answered 502/503 during a server restart,
 * or while a captive portal answered an HTML 403, was neither saved nor queued: the user saw an
 * error for a write the queue exists to protect. Every queued kind carries the key minted before
 * the first attempt, so capturing a 5xx is replay-safe even when the server committed the row
 * before the proxy gave up on it.
 *
 * Capture-first returns the durable local receipt before the network verdict. A JSON refusal
 * must remain visible in the queue and stop replay; it must never count as a completed reading.
 *
 * The real repository over a real Retrofit client and MockWebServer; the HTTP answers are built
 * here rather than through `FakeApi`, which stamps every response `application/json` and so could
 * never produce an appliance's HTML.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@SuppressLint("RestrictedApi")
class QuickLogCaptureTest {
    private data class FrozenWrapper(val kind: String, val path: String, val json: String,
        val call: suspend (DossierMDRepository) -> QuickLogOutcome)
    private val frozenWrappers = listOf(
        FrozenWrapper("measurement", "measurements", """{ "member_id":"mem-1", "metric_type":"weight","value":72.5,"measured_at":"2026-10-16T08:15:00Z", "notes":"café 🌱", "explicit_null":null }""") { it.logMeasurement(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "metric_type":"weight","value":72.5,"measured_at":"2026-10-16T08:15:00Z", "notes":"changed live draft", "explicit_null":null }""", MeasurementCreate::class.java), confirmOffline = false) },
        FrozenWrapper("dose", "doses", """{ "member_id":"mem-1", "name":"Fictional dose","taken_at":"2026-10-16T08:15:00Z", "notes":"café 🌱", "explicit_null":null }""") { it.logDose(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "name":"Fictional dose","taken_at":"2026-10-16T08:15:00Z", "notes":"changed live draft", "explicit_null":null }""", DoseLogCreate::class.java)) },
        FrozenWrapper("sleep", "sleep-entries", """{ "member_id":"mem-1", "night_of":"2026-10-16", "notes":"café 🌱", "explicit_null":null }""") { it.logSleep(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "night_of":"2026-10-16", "notes":"changed live draft", "explicit_null":null }""", SleepEntryCreate::class.java)) },
        FrozenWrapper("supplement_intake", "supplements/s/log", """{ "member_id":"mem-1", "taken_at":"2026-10-16T08:15:00Z", "notes":"café 🌱", "explicit_null":null }""") { it.logSupplementIntake(FAMILY, "s", com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "taken_at":"2026-10-16T08:15:00Z", "notes":"changed live draft", "explicit_null":null }""", SupplementIntakeCreate::class.java)) },
        FrozenWrapper("intimacy", "intimacy-log", """{ "member_id":"mem-1", "logged_on":"2026-10-16", "notes":"café 🌱", "explicit_null":null }""") { it.logIntimacy(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "logged_on":"2026-10-16", "notes":"changed live draft", "explicit_null":null }""", IntimacyLogCreate::class.java)) },
        FrozenWrapper("food_entry", "food-entries", """{ "member_id":"mem-1", "logged_on":"2026-10-16","name":"Apple","nutrients":{}, "notes":"café 🌱", "explicit_null":null }""") { it.logFood(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "logged_on":"2026-10-16","name":"Apple","nutrients":{}, "notes":"changed live draft", "explicit_null":null }""", FoodEntryCreate::class.java)) },
        FrozenWrapper("meal_preset_log", "meal-presets/p/log", """{ "member_id":"mem-1", "logged_on":"2026-10-16", "notes":"café 🌱", "explicit_null":null }""") { it.logMealPreset(FAMILY, "p", com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "logged_on":"2026-10-16", "notes":"changed live draft", "explicit_null":null }""", MealPresetLog::class.java)) },
        FrozenWrapper("checkin", "daily-checkins", """{ "member_id":"mem-1", "logged_on":"2026-10-16", "notes":"café 🌱", "explicit_null":null }""") { it.logCheckin(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "logged_on":"2026-10-16", "notes":"changed live draft", "explicit_null":null }""", DailyCheckinCreate::class.java)) },
        FrozenWrapper("stand_test", "stand-tests", """{ "member_id":"mem-1", "taken_at":"2026-10-16T08:15:00Z","supine_hr":60, "notes":"café 🌱", "explicit_null":null }""") { it.logStandTest(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "taken_at":"2026-10-16T08:15:00Z","supine_hr":60, "notes":"changed live draft", "explicit_null":null }""", StandTestCreate::class.java)) },
        FrozenWrapper("episode", "episodes", """{ "member_id":"mem-1", "started_at":"2026-10-16T08:15:00Z","kind":"migraine", "notes":"café 🌱", "explicit_null":null }""") { it.logEpisode(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "started_at":"2026-10-16T08:15:00Z","kind":"migraine", "notes":"changed live draft", "explicit_null":null }""", EpisodeCreate::class.java)) },
        FrozenWrapper("journal_entry", "journal-entries", """{ "member_id":"mem-1", "entry_date":"2026-10-16","text":"Fictional", "notes":"café 🌱", "explicit_null":null }""") { it.saveJournalEntry(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "entry_date":"2026-10-16","text":"Fictional", "notes":"changed live draft", "explicit_null":null }""", JournalEntryUpsert::class.java)) },
        FrozenWrapper("cycle_log", "cycle-logs", """{ "member_id":"mem-1", "logged_on":"2026-10-16", "notes":"café 🌱", "explicit_null":null }""") { it.logCycleDay(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "logged_on":"2026-10-16", "notes":"changed live draft", "explicit_null":null }""", CycleLogCreate::class.java)) },
        FrozenWrapper("newborn_log", "newborn-logs", """{ "member_id":"mem-1", "started_at":"2026-10-16T08:15:00Z","kind":"feed", "notes":"café 🌱", "explicit_null":null }""") { it.logNewborn(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "started_at":"2026-10-16T08:15:00Z","kind":"feed", "notes":"changed live draft", "explicit_null":null }""", NewbornLogCreate::class.java)) },
        FrozenWrapper("pregnancy_log", "pregnancy-logs", """{ "member_id":"mem-1", "pregnancy_id":"p","started_at":"2026-10-16T08:15:00Z","kind":"kick", "notes":"café 🌱", "explicit_null":null }""") { it.logPregnancyEvent(FAMILY, com.google.gson.Gson().fromJson("""{ "member_id":"mem-1", "pregnancy_id":"p","started_at":"2026-10-16T08:15:00Z","kind":"kick", "notes":"changed live draft", "explicit_null":null }""", PregnancyLogCreate::class.java)) },
        FrozenWrapper("workout", "workout-sessions", """{ "member_id":"mem-1", "activity_type":"run", "notes":"café 🌱", "route":null }""") {
            val key = kotlinx.coroutines.currentCoroutineContext()[com.dossiermd.data.offline.CaptureIdentity]?.idempotencyKey ?: java.util.UUID.randomUUID().toString()
            it.logWorkout(FAMILY, """{"member_id":"mem-1","notes":"changed live draft"}""", key)
        },
    )

    @Test fun everyWrapperConsumesFrozenCaptureBytesAndIdsOnlyReplayAfterRestart() = runSessionIo {
        for ((index, wrapper) in frozenWrappers.withIndex()) {
            OfflineState.markOnline()
            val saved = java.util.concurrent.ConcurrentHashMap<String, String>()
            val sent = java.util.concurrent.CopyOnWriteArrayList<Triple<String, String, String>>()
            server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
                override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                    if (request.method !in listOf("POST", "PUT")) return MockResponse().setResponseCode(503)
                    val key = requireNotNull(request.getHeader("Idempotency-Key"))
                    sent.add(Triple(key, requireNotNull(request.path), request.body.readUtf8()))
                    val first = saved.putIfAbsent(key, "saved-$index") == null
                    return MockResponse().setHeader("Content-Type", "application/json")
                        .setResponseCode(if (first) 503 else 201)
                        .setBody(if (first) "{}" else """{"id":"saved-$index","idempotent_replay":true}""")
                }
            }
            val key = "frozen-wrapper-$index"
            val identity = com.dossiermd.data.offline.CaptureIdentity(key, capturedAtEpochMs = clock.wall,
                ownerGeneration = repo.tokens.formEpoch.value, frozenBodyJson = wrapper.json,
                userId = "user-1", familyId = FAMILY, endpoint = wrapper.path)
            kotlinx.coroutines.withContext(identity) { assertEquals(if (wrapper.kind == "workout") QuickLogOutcome.SAVED_OFFLINE else QuickLogOutcome.CAPTURED, wrapper.call(repo)) }
            awaitSender { sent.size == 1 && OfflineState.offline }
            val oldQueue = repo.offlineQueue()!!
            oldQueue.sendMutex.lock(); oldQueue.sendMutex.unlock()
            val captured = oldQueue.snapshot().single()
            assertEquals(wrapper.json, captured.bodyJson); assertEquals(key, captured.idempotencyKey)
            assertEquals(wrapper.kind, captured.kind)
            assertEquals(wrapper.json, sent.single().third)
            // Reopen the encrypted bytes, then use the production replay drain and its lease.
            val reopened = OfflineVault(tmp.root, { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
            reopened.setActiveScope("user-1", FAMILY)
            val replacement = DossierMDRepository(repo.rawApi, repo.tokens, HealthConnectManager(RuntimeEnvironment.getApplication()), vault = reopened)
            assertEquals(captured, replacement.offlineQueue()!!.snapshot().single())
            com.dossiermd.data.offline.drainOfflineQueue(replacement) { error("Unexpected refusal") }
            assertEquals(2, sent.size); assertEquals(sent[0], sent[1]); assertEquals(1, saved.size)
            val acknowledged = replacement.offlineQueue()!!.projectionSnapshot().single()
            assertEquals("saved-$index", acknowledged.confirmedId); assertFalse(acknowledged.willReplay)
            replacement.offlineQueue()!!.remove(key)
            // The replacement shares tokens with the live fixture; retire only its own sender.
            val scope = org.robolectric.util.ReflectionHelpers.getField<kotlinx.coroutines.CoroutineScope>(replacement, "vaultScope")
            scope.cancel()
            scope.coroutineContext[kotlinx.coroutines.Job]?.join()
            oldQueue.remove(key)
        }
    }

    @Test fun aSendRefusedByTheAppLockKeepsTheEntryAndIsNotAnOutage(): Unit = runSessionIo {
        val refused = java.util.concurrent.atomic.AtomicInteger()
        val lockedApi = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, _ ->
            refused.incrementAndGet()
            throw com.dossiermd.data.offline.AppLockedException()
        } as ApiService
        val locked = DossierMDRepository(lockedApi, repo.tokens, HealthConnectManager(RuntimeEnvironment.getApplication()), vault = org.robolectric.util.ReflectionHelpers.getField(repo, "vault"))
        assertEquals(QuickLogOutcome.CAPTURED, locked.logMeasurement(FAMILY, reading, confirmOffline = false))
        awaitSender { refused.get() == 1 }
        val queue = locked.offlineQueue()!!
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        assertTrue(queue.snapshot().single().willReplay)
        assertFalse("a lock is not an outage", OfflineState.offline)
        val scope = org.robolectric.util.ReflectionHelpers.getField<kotlinx.coroutines.CoroutineScope>(locked, "vaultScope")
        scope.cancel()
        scope.coroutineContext[kotlinx.coroutines.Job]!!.join()
    }

    /** The dose on disk from the tick is the one the closing Undo window sends: one entry, one POST. */
    @Test fun aHeldTickIsSentOnceWhenItsWindowClosesAndNeverForAnotherOwner() = runSessionIo {
        val wrapper = frozenWrappers.single { it.kind == "supplement_intake" }
        val sent = java.util.concurrent.CopyOnWriteArrayList<String?>()
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                if (request.method == "POST") sent.add(request.getHeader("Idempotency-Key"))
                return MockResponse().setResponseCode(503)
            }
        }
        val epoch = repo.tokens.formEpoch.value
        val dose = com.dossiermd.data.offline.OfflineQueue.PendingWrite("held-tick-1", wrapper.kind, FAMILY, wrapper.path, wrapper.json, clock.wall)
        assertFalse(repo.holdTicked(listOf(dose), epoch + 1))
        assertFalse(repo.holdTicked(listOf(dose.copy(familyId = "another-family")), epoch))
        assertTrue(repo.holdTicked(listOf(dose), epoch))
        val queue = repo.offlineQueue()!!
        assertTrue(queue.snapshot().isEmpty()); assertTrue(sent.isEmpty())
        val identity = com.dossiermd.data.offline.CaptureIdentity(dose.idempotencyKey, capturedAtEpochMs = clock.wall,
            ownerGeneration = epoch, frozenBodyJson = wrapper.json, userId = "user-1", familyId = FAMILY, endpoint = wrapper.path)
        kotlinx.coroutines.withContext(identity) { assertEquals(QuickLogOutcome.CAPTURED, wrapper.call(repo)) }
        awaitSender { sent.size == 1 && OfflineState.offline }
        assertEquals(dose.idempotencyKey, sent.single())
        assertEquals(listOf(dose.idempotencyKey), queue.snapshot().map { it.idempotencyKey })

        val undone = dose.copy(idempotencyKey = "held-tick-2")
        assertTrue(repo.holdTicked(listOf(undone), epoch))
        repo.undoTicked(setOf(undone.idempotencyKey))
        assertEquals("only the saved dose is left", listOf(dose.idempotencyKey),
            (queue.open() as com.dossiermd.data.offline.QueueOpen.Entries).entries.map { it.idempotencyKey })
        assertEquals(1, sent.size)

        val cutOff = dose.copy(idempotencyKey = "held-tick-3")
        var drains = 0
        repo.scheduleUserRetry = { drains++ }
        assertTrue(repo.holdTicked(listOf(cutOff), epoch))
        assertTrue("its own save never ran", repo.releaseTicked(setOf(cutOff.idempotencyKey)))
        assertFalse(repo.releaseTicked(setOf(cutOff.idempotencyKey, dose.idempotencyKey)))
        assertEquals(1, drains)
        assertTrue(queue.snapshot().any { it.idempotencyKey == cutOff.idempotencyKey })
    }

    /** An unsent entry is replaced only while nothing is being sent: the one on its way stays as it is. */
    @Test fun aCycleDayOnItsWayIsNotReplaced() = runSessionIo {
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest) = MockResponse().setResponseCode(503)
        }
        val queue = repo.offlineQueue()!!
        val first = com.dossiermd.data.offline.OfflineQueue.PendingWrite("cycle-day-1", "cycle_log", FAMILY, "cycle-logs",
            """{"member_id":"mem-1","logged_on":"2026-10-16","notes":"First"}""", clock.wall)
        queue.enqueue(first)
        val newer = CycleLogCreate("mem-1", "2026-10-16", notes = "Second")
        queue.sendMutex.lock()
        try {
            assertTrue(runCatching { repo.logCycleDay(FAMILY, newer, "cycle-day-2", replaces = first.idempotencyKey) }
                .exceptionOrNull() is com.dossiermd.data.offline.UnsentEntryGone)
        } finally { queue.sendMutex.unlock() }
        assertEquals(listOf(first), queue.snapshot())
        repo.logCycleDay(FAMILY, newer, "cycle-day-2", replaces = first.idempotencyKey)
        assertEquals("cycle-day-2", queue.snapshot().single().idempotencyKey)
        awaitSender { OfflineState.offline }
        queue.sendMutex.lock(); queue.sendMutex.unlock()
    }

    @Test fun everyWrapperKeepsMalformedSuccessReplayableWithoutInventingARefusal() = runSessionIo {
        for ((index, wrapper) in frozenWrappers.withIndex()) {
            OfflineState.markOnline()
            answer(201, "application/json", """{"id":true}""")
            val key = "malformed-wrapper-$index"
            kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(key)) { wrapper.call(repo) }
            requireNotNull(server.takeRequest(5, TimeUnit.SECONDS))
            val queue = repo.offlineQueue()!!
            queue.sendMutex.lock(); queue.sendMutex.unlock()
            val retained = queue.snapshot().single()
            assertTrue(wrapper.kind, retained.willReplay); assertNull(retained.failureStatus); assertNull(retained.confirmedId)
            assertEquals(wrapper.kind == "workout", OfflineState.offline); assertTrue(repo.hasSession()); queue.remove(key)
        }
    }

    @Test fun frozenCaptureScopeMismatchCannotEnqueueOrSend() = runSessionIo {
        for (identity in listOf(
            com.dossiermd.data.offline.CaptureIdentity("wrong-family-0001", frozenBodyJson = "{}", familyId = "other"),
            com.dossiermd.data.offline.CaptureIdentity("wrong-user-0001", frozenBodyJson = "{}", userId = "other"),
            com.dossiermd.data.offline.CaptureIdentity("wrong-path-0001", frozenBodyJson = "{}", endpoint = "doses"))) {
            try { kotlinx.coroutines.withContext(identity) { repo.logMeasurement(FAMILY, reading, confirmOffline = false) }; org.junit.Assert.fail("stale capture scope") }
            catch (_: kotlinx.coroutines.CancellationException) { }
        }
        assertEquals(0, server.requestCount); assertTrue(repo.offlineQueue()!!.snapshot().isEmpty())
    }

    @Test fun cancellationBeforeEnqueueCannotClaimCapture() = runSessionIo {
        var cancelled = false
        launch(start = kotlinx.coroutines.CoroutineStart.UNDISPATCHED) {
            kotlinx.coroutines.currentCoroutineContext().cancel()
            try { repo.logMeasurement(FAMILY, reading, confirmOffline = false) }
            catch (_: kotlinx.coroutines.CancellationException) { cancelled = true }
        }.join()
        assertTrue(cancelled)
        assertTrue(repo.offlineQueue()!!.snapshot().isEmpty())
        assertEquals(0, server.requestCount)
    }
    @Test fun measurementCreateReceiptAcceptsFullAndReplayButRejectsUnverifiedIds() {
        val gson = com.google.gson.Gson()
        for (body in listOf("""{"id":"saved-1","idempotent_replay":true}""",
            """{"id":"saved-1","member_id":"mem-1","metric_type":"weight","value":72.5,"measured_at":"2026-10-16T08:15:00Z"}""")) {
            val receipt = gson.fromJson(body, MeasurementCreateReceipt::class.java)
            assertEquals("saved-1", receipt.verifiedId())
            assertEquals(body.contains("idempotent_replay"), receipt.idempotent_replay)
        }
        for (body in listOf("{}", """{"id":null}""", """{"id":4}""", """{"id":true}""",
            """{"id":""}""", """{"id":"  "}""", "[]", "")) {
            assertTrue(body, runCatching { gson.fromJson(body, MeasurementCreateReceipt::class.java).verifiedId() }.isFailure)
        }
    }
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val clock = com.dossiermd.MutableRetryClock()
    private val workTasks = PausedExecutorService()
    private val workOperations = java.util.concurrent.Executors.newSingleThreadExecutor()
    private lateinit var workManager: WorkManagerImpl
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
        val vault = OfflineVault(tmp.root, { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
        vault.setActiveScope("user-1", FAMILY)
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .client(okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        // Pause worker bodies so only the direct sender runs; cancellation operations must
        // still finish for credential retirement. work-testing is not a dependency here.
        workManager = WorkManagerImpl(ctx, Configuration.Builder()
            .setExecutor(workTasks).setWorkerCoroutineContext(workTasks.asCoroutineDispatcher())
            .setTaskExecutor(workOperations).build())
        WorkManagerImpl.setDelegate(workManager)
        val tokens = TokenStore(ctx, apiBase = { server.url("/").toString() })
        runSessionIo { tokens.clear(); tokens.save(TokenPair("capture-access", "capture-refresh")) }
        repo = DossierMDRepository(service, tokens, HealthConnectManager(ctx), vault = vault, appContext = ctx)
    }

    @After fun teardown() {
        try {
            if (::repo.isInitialized) runSessionIo {
                stopSessionWorkers(repo)
                repo.tokens.clear()
                repo.tokens.reminderPublication.currentRetirement?.finish()
            }
        } finally {
            WorkManagerImpl.setDelegate(null)
            // No workDatabase.close(): WorkDatabase is a Room type and Room is not on this module's test
            // classpath (work-runtime keeps it an implementation dependency). Robolectric resets the
            // application per test; retire the paused executors here.
            workTasks.shutdownNow()
            workOperations.shutdownNow()
            OfflineState.markOnline()
            server.shutdown()
        }
    }

    private fun answer(code: Int, contentType: String, body: String) {
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", contentType).setBody(body))
    }

    /** The capture must reuse the key the online attempt already carried: the proxy may have given
     *  up on a request the server went on to commit, and only the SAME key makes the replay answer
     *  that row's receipt instead of creating a second reading. */
    private suspend fun assertCapturedUnderTheOnlineKey(outcome: QuickLogOutcome) {
        assertEquals(QuickLogOutcome.CAPTURED, outcome)
        val sentKey = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)) { "The queued sender did not issue a request" }.getHeader("Idempotency-Key")
        awaitSender { OfflineState.offline }
        val queued = repo.offlineQueue()!!.snapshot().single()
        assertEquals(sentKey, queued.idempotencyKey)
        assertEquals("measurement", queued.kind)
        assertEquals(FAMILY, queued.familyId)
        assertEquals("measurements", queued.pathSuffix)
        assertEquals("POST", queued.method)
        assertTrue(queued.willReplay)
        assertTrue("a captured write marks the app known-offline", OfflineState.offline)
        assertTrue(repo.hasSession())
    }

    @Test fun invalidMeasurementSuccessNeverAcknowledgesOrRefusesTheCapture() = runSessionIo {
        val queue = repo.offlineQueue()!!
        for ((index, body) in listOf("{}", """{"id":null}""", """{"id":false}""", """{"id":4}""",
            """{"id":" "}""", "[]", "{", "").withIndex()) {
            answer(201, "application/json", body)
            val key = "invalid-measurement-$index"
            kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(key)) {
                assertEquals(QuickLogOutcome.CAPTURED, repo.logMeasurement(FAMILY, reading, confirmOffline = false))
            }
            val request = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)) { "The queued sender did not issue a request" }
            queue.sendMutex.lock(); queue.sendMutex.unlock()
            val retained = queue.snapshot().single { it.idempotencyKey == key }
            assertEquals(request.body.readUtf8(), retained.bodyJson)
            assertEquals(key, request.getHeader("Idempotency-Key"))
            assertTrue(retained.willReplay); assertEquals(null, retained.failureStatus)
            assertEquals(null, retained.confirmedId)
            assertFalse(OfflineState.offline); assertTrue(repo.hasSession())
            queue.remove(key)
        }
    }

    @Test fun jsonOutagesAndRateLimitKeepOriginalCaptureAndSession() = runSessionIo {
        val queue = repo.offlineQueue()!!
        for ((status, contentType) in listOf(500 to "application/json", 503 to "application/json",
            429 to "application/json", 422 to "application/json", 403 to "application/json",
            401 to "text/html", 403 to "text/html")) {
            OfflineState.markOnline()
            answer(status, contentType, if (contentType == "text/html") "<html>Portal</html>" else """{"detail":"Synthetic response"}""")
            val key = "matrix-measurement-$status-${contentType.substringAfter('/')}"
            kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(key)) {
                repo.logMeasurement(FAMILY, reading, confirmOffline = false)
            }
            val request = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)) { "The queued sender did not issue a request" }
            queue.sendMutex.lock(); queue.sendMutex.unlock()
            val retained = queue.snapshot().single { it.idempotencyKey == key }
            assertEquals(request.body.readUtf8(), retained.bodyJson)
            assertEquals(key, request.getHeader("Idempotency-Key"))
            val refused = contentType == "application/json" && status < 500
            assertEquals(if (refused) status else null, retained.failureStatus)
            assertEquals(!refused, retained.willReplay)
            assertTrue(repo.hasSession()); queue.remove(key)
        }
    }

    @Test fun failedLocalAcknowledgementLeavesOriginalCaptureReplayable() = runSessionIo {
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                java.io.File(tmp.root, "user-1/queue.bin.tmp").mkdirs()
                return MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json")
                    .setBody("""{"id":"saved-1","idempotent_replay":true}""")
            }
        }
        repo.logMeasurement(FAMILY, reading, confirmOffline = false)
        val request = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)) { "The queued sender did not issue a request" }
        val queue = repo.offlineQueue()!!
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        val retained = queue.snapshot().single()
        assertEquals(request.getHeader("Idempotency-Key"), retained.idempotencyKey)
        assertEquals(request.body.readUtf8(), retained.bodyJson)
        assertTrue(retained.willReplay); assertEquals(null, retained.failureStatus)
        assertFalse(OfflineState.offline); assertTrue(repo.hasSession())
        java.io.File(tmp.root, "user-1/queue.bin.tmp").delete()
        val reopened = OfflineVault(tmp.root, { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
        assertEquals(retained, reopened.queue("user-1").snapshot().single())
    }

    @Test fun directCaptureAndWorkoutRespectAgeBeforeEveryHttpWrite() = runSessionIo {
        repo.tokens.save(TokenPair("access", "refresh"))
        val generation = repo.tokens.formEpoch.value
        val q = repo.offlineQueue()!!
        for ((index, age) in listOf(358L * 86_400_000, 365L * 86_400_000 + 1).withIndex()) {
            val captured = clock.wall - age
            val identity = com.dossiermd.data.offline.CaptureIdentity("aged-reading-$index", capturedAtEpochMs = captured, ownerGeneration = generation)
            kotlinx.coroutines.withContext(identity) { repo.logMeasurement(FAMILY, reading, confirmOffline = false) }
            awaitSender { q.snapshot().any { it.idempotencyKey == identity.idempotencyKey && it.retryBlockedReason == "expired" } }
            val workout = "aged-workout-$index"
            val result = kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(workout, capturedAtEpochMs = captured, ownerGeneration = generation)) {
                repo.logWorkout(FAMILY, "{\"member_id\":\"mem-1\"}", workout)
            }
            assertEquals(QuickLogOutcome.SAVED_OFFLINE, result)
            assertEquals("expired", q.snapshot().first { it.idempotencyKey == workout }.retryBlockedReason)
            assertEquals(0, server.requestCount); assertTrue(repo.hasSession())
        }
        answer(201, "application/json", "{\"id\":\"saved-workout\",\"idempotent_replay\":true}")
        val outcome = kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity("safe-workout-key", capturedAtEpochMs = clock.wall - 358L * 86_400_000 + 1, ownerGeneration = generation)) {
            repo.logWorkout(FAMILY, "{\"member_id\":\"mem-1\"}", "safe-workout-key")
        }
        assertEquals(QuickLogOutcome.SYNCED, outcome); assertEquals(1, server.requestCount)
        val request = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)) { "The queued sender did not issue a request" }
        assertEquals("safe-workout-key", request.getHeader("Idempotency-Key"))
        assertEquals("{\"member_id\":\"mem-1\"}", request.body.readUtf8())
    }

    @Test fun captureConfirmationCannotPublishAfterOwnerChangesOnTheMainQueue() = runBlocking {
        org.robolectric.shadows.ShadowToast.reset()
        org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).pause()
        OfflineState.markOffline(null)
        repo.tokens.save(TokenPair("access", "refresh"))
        repo.logMeasurement(FAMILY, reading, confirmOffline = true)
        repo.tokens.clear(); repo.tokens.save(TokenPair("replacement-access", "replacement-refresh"))
        org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
        org.junit.Assert.assertNull(org.robolectric.shadows.ShadowToast.getTextOfLatestToast())
        assertEquals(0, server.requestCount)
        assertEquals(1, repo.offlineQueue()!!.snapshot().size)
    }

    @Test fun staleCaptureGenerationCannotEnqueueForTheReplacementOwner() = runSessionIo {
        repo.tokens.save(TokenPair("access", "refresh"))
        val generation = repo.tokens.formEpoch.value
        repo.tokens.clear(); repo.tokens.save(TokenPair("new-access", "new-refresh"))
        val identity = com.dossiermd.data.offline.CaptureIdentity("stale-owner-key", capturedAtEpochMs = clock.wall, ownerGeneration = generation)
        try { kotlinx.coroutines.withContext(identity) { repo.logMeasurement(FAMILY, reading, confirmOffline = false) }; org.junit.Assert.fail("stale owner") }
        catch (_: kotlinx.coroutines.CancellationException) { }
        assertTrue(repo.offlineQueue()!!.snapshot().isEmpty()); assertEquals(0, server.requestCount)
    }

    /** No family keys on hand is no verdict on the entry: it waits, and the unlock sends it.
     *  TWIN: iOS QuickLogCaptureTests.testAVaultKeys428KeepsTheEntryAndTheUnlockSendsIt. */
    @Test fun aVaultKeys428KeepsTheEntryAndTheUnlockSendsIt() = runSessionIo {
        val queue = repo.offlineQueue()!!
        var replays = 0
        repo.scheduleSessionReplay = { replays++ }
        answer(428, "application/json", """{"detail":{"code":"vault_locked","family_id":"$FAMILY"}}""")
        assertEquals(QuickLogOutcome.CAPTURED, repo.logSupplementIntake(FAMILY, "s", SupplementIntakeCreate(), headless = true, awaitSync = true))
        requireNotNull(server.takeRequest(5, TimeUnit.SECONDS))
        val kept = queue.snapshot().single()
        assertTrue(kept.willReplay); assertNull(kept.failureStatus)
        assertFalse(OfflineState.offline); assertTrue(repo.hasSession())
        repo.onVaultUnlocked()
        assertEquals("the unlock asks for a replay", 1, replays)
        queue.remove(kept.idempotencyKey)

        // Any other 428 is still a refusal.
        answer(428, "application/json", """{"detail":"Precondition required"}""")
        assertTrue(runCatching { repo.logSupplementIntake(FAMILY, "s", SupplementIntakeCreate(), headless = true, awaitSync = true) }
            .exceptionOrNull() is RefusedForReviewException)
        assertEquals(428, queue.snapshot().single().failureStatus)
    }

    @Test fun aProxy503DuringARestartCapturesTheReading() = runSessionIo {
        answer(503, "text/html", "<html><body><h1>503 Service Temporarily Unavailable</h1></body></html>")

        assertCapturedUnderTheOnlineKey(repo.logMeasurement(FAMILY, reading, confirmOffline = false))
    }

    @Test fun aProxy502CapturesTheReading() = runSessionIo {
        answer(502, "text/html", "<html>502 Bad Gateway</html>")

        assertCapturedUnderTheOnlineKey(repo.logMeasurement(FAMILY, reading, confirmOffline = false))
    }

    @Test fun aCaptivePortalsHtml403CapturesInsteadOfRefusing() = runSessionIo {
        answer(403, "text/html", "<html><body>Sign in to Hospital Guest Wi-Fi</body></html>")

        assertCapturedUnderTheOnlineKey(repo.logMeasurement(FAMILY, reading, confirmOffline = false))
    }

    @Test fun aReverseProxyAuthGatesHtml401CapturesInsteadOfRefusing() = runSessionIo {
        answer(401, "text/html; charset=utf-8", "<html><body>Authelia — please log in</body></html>")

        assertCapturedUnderTheOnlineKey(repo.logMeasurement(FAMILY, reading, confirmOffline = false))
    }

    private suspend fun awaitSender(condition: suspend () -> Boolean) {
        withTimeout(5_000) { while (!condition()) delay(10) }
    }

    @Test fun aCaptureWithoutCredentialsStaysQueuedWithoutSending() = runSessionIo {
        repo.tokens.clear()
        assertEquals(QuickLogOutcome.CAPTURED, repo.logMeasurement(FAMILY, reading, confirmOffline = false))
        assertNull(server.takeRequest(250, TimeUnit.MILLISECONDS))
        assertEquals(0, server.requestCount)
        val receipt = requireNotNull(repo.offlineQueue()).snapshot().single()
        assertTrue(receipt.willReplay)
        assertNull(receipt.failureStatus)
        assertFalse(OfflineState.offline)
    }

    @Test fun anEpisodeConfirmationIsAvailableToTheMountedRead() = runSessionIo {
        answer(200, "application/json", """{"id":"episode-1","member_id":"mem-1","kind":"dose_change","started_at":"2026-10-08T12:00:00Z"}""")
        answer(200, "application/json", "[]")
        assertEquals(QuickLogOutcome.CAPTURED, repo.logEpisode(FAMILY, EpisodeCreate(
            member_id = "mem-1", kind = "dose_change", started_at = "2026-10-08T12:00:00Z",
        )))
        val sentKey = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)) { "The queued sender did not issue a request" }.getHeader("Idempotency-Key")
        awaitSender { repo.offlineQueue()!!.projectionSnapshot().any { it.confirmedId == "episode-1" } }
        val receipt = repo.offlineQueue()!!.projectionSnapshot().single()
        assertEquals(sentKey, receipt.idempotencyKey)
        assertEquals("episode-1", receipt.confirmedId)
        assertFalse(receipt.willReplay)
    }

    // TWIN: iOS QuickLogCaptureTests.testSleepRefusalIsObservedAfterDurableCapture.
    @Test fun sleepRefusalKeepsTheLiveEditorAndEncryptedReceipt() = runSessionIo {
        repo.tokens.save(TokenPair("access", "refresh"))
        answer(422, "application/json", """{"detail":"Time asleep can't be longer than time in bed."}""")
        try {
            repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02", duration_min = 420.5, journal = "draft", duration_basis = "reported"))
            org.junit.Assert.fail("A live refusal must reach the editor")
        } catch (error: retrofit2.HttpException) {
            assertEquals(422, error.code())
            assertTrue(error.response()!!.errorBody()!!.string().contains("Time asleep"))
        }
        val receipt = repo.offlineQueue()!!.snapshot().single()
        assertEquals(422, receipt.failureStatus)
        assertFalse(receipt.willReplay)
        assertTrue(receipt.bodyJson.contains("draft"))
        assertFalse(OfflineState.offline)
        drainOfflineQueue(repo) {}
        assertEquals(1, server.requestCount)
    }

    /** A keyed sleep form corrects a live 422 under the SAME key. The server commits no
     *  receipt for a refused request (the reservation rolls back with it), so the corrected body
     *  replaces the refused capture and sends once; Needs review is empty afterwards.
     *  TWIN: iOS QuickLogCaptureTests.testKeyedSleepCorrectionAfterALiveRefusalSendsOnce. */
    @Test fun keyedSleepCorrectionAfterALiveRefusalSendsOnceWithTheNewBody() = runSessionIo {
        repo.tokens.save(TokenPair("access", "refresh"))
        val key = "sleep-form-key-0001"
        answer(422, "application/json", """{"detail":"Time asleep can't be longer than time in bed."}""")
        try {
            repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02", duration_min = 900.0, duration_basis = "reported"), idempotencyKey = key)
            org.junit.Assert.fail("The live refusal must reach the editor")
        } catch (error: retrofit2.HttpException) {
            assertEquals(422, error.code())
        }
        answer(201, "application/json", """{"id":"sleep-1","member_id":"mem-1","night_of":"2026-07-02"}""")
        repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02", duration_min = 420.0, duration_basis = "reported"), idempotencyKey = key)
        // ">= 2", not "== 2": the acknowledged send also tops up the vault's sleep dataset with a GET, and
        // that third request can land between two polls - an exact count then never matches again.
        awaitSender { server.requestCount >= 2 && repo.offlineQueue()!!.snapshot().none { it.failureStatus != null } }
        val first = server.takeRequest(5, TimeUnit.SECONDS)!!
        val second = server.takeRequest(5, TimeUnit.SECONDS)!!
        assertEquals(key, first.getHeader("Idempotency-Key"))
        assertEquals(key, second.getHeader("Idempotency-Key"))
        assertTrue(first.body.readUtf8().contains("900"))
        assertTrue(second.body.readUtf8().contains("420"))
        assertTrue("Needs review is empty", repo.offlineQueue()!!.snapshot().none { it.failureStatus != null })
        drainOfflineQueue(repo) {}
        // Only a second WRITE is a duplicate. The vault top-up GET after the acknowledgement lands whenever
        // the repository scope gets CPU, so counting every request passed or failed on that race. The drain
        // above has already run any replay under the send lease, so a duplicate would be recorded by now.
        val rest = generateSequence { server.takeRequest(250, TimeUnit.MILLISECONDS) }.toList()
        assertTrue("the corrected night is sent once, nothing duplicated: ${rest.map { it.method + " " + it.path }}",
            rest.none { it.method == "POST" || it.method == "PUT" })
    }

    @Test fun sleepObservesARefusalThatReplayParkedBeforeItsSender() = runSessionIo {
        val queue = repo.offlineQueue()!!
        queue.sendMutex.lock()
        val sending = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Default).async {
            repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02"))
        }
        awaitSender { queue.snapshot().size == 1 }
        queue.setFailure(queue.snapshot().single().idempotencyKey, 422, """{"detail":"Refused sleep"}""")
        queue.sendMutex.unlock()
        try { sending.await(); org.junit.Assert.fail("The parked refusal must keep the editor open") }
        catch (error: retrofit2.HttpException) { assertEquals(422, error.code()) }
    }

    @Test fun sleepDoesNotResubmitWhenReplayAcknowledgedBeforeItsSender() = runSessionIo {
        val queue = repo.offlineQueue()!!
        queue.sendMutex.lock()
        val sending = async { repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02")) }
        try {
            awaitSender { queue.snapshot().size == 1 }
            // Replay owns this lease and has already committed the capture's receipt.
            queue.acknowledge(queue.snapshot().single().idempotencyKey, "sleep-1")
        } finally { queue.sendMutex.unlock() }
        assertEquals(QuickLogOutcome.CAPTURED, withTimeout(5_000) { sending.await() })
        assertEquals("sleep-1", queue.projectionSnapshot().single().confirmedId)
        assertEquals(0, server.requestCount)
    }

    @Test fun offlineSleepStillReturnsItsDurableCapture() = runSessionIo {
        OfflineState.markOffline(null)
        answer(503, "text/html", "offline")
        assertEquals(QuickLogOutcome.SAVED_OFFLINE, repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02")))
        assertEquals(1, repo.offlineQueue()!!.snapshot().size)
    }

    // TWIN: iOS QuickLogCaptureTests.testSleepLeaseWaitExpiresWithoutCancellingTheSender.
    @Test fun sleepLeaseWaitExpiresWithoutCancellingTheSender() = runSessionIo {
        repo.tokens.save(TokenPair("access", "refresh"))
        val posts = java.util.concurrent.CopyOnWriteArrayList<okhttp3.mockwebserver.RecordedRequest>()
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                if (request.method == "POST") posts += request
                return MockResponse().setHeader("Content-Type", "application/json").setBody(
                    if (request.method == "POST") """{"id":"sleep-1","member_id":"mem-1","night_of":"2026-07-02"}""" else "[]")
            }
        }
        val queue = repo.offlineQueue()!!
        queue.sendMutex.lock()
        val sending = async { repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02")) }
        val key: String
        try {
            awaitSender { queue.snapshot().size == 1 }
            key = queue.snapshot().single().idempotencyKey
            assertEquals(QuickLogOutcome.CAPTURED,
                withTimeoutOrNull(OfflinePolicy.WRITE_DEADLINE_MS + 2_000) { sending.await() })
            assertTrue(queue.snapshot().single().willReplay)
            assertTrue(posts.isEmpty())
        } finally { queue.sendMutex.unlock() }
        // Closing the editor did not cancel the sender waiting on the replay lease.
        awaitSender { queue.projectionSnapshot().any { it.confirmedId == "sleep-1" } }
        drainOfflineQueue(repo) {}
        drainOfflineQueue(repo) {}
        assertEquals(listOf(key), posts.map { it.getHeader("Idempotency-Key") })
    }

    @Test fun sleepTransportFailureClosesOnCaptureAndReplaysWithTheSameKey() = runSessionIo {
        repo.tokens.save(TokenPair("access", "refresh"))
        server.enqueue(MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertEquals(QuickLogOutcome.CAPTURED, repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02")))
        val first = server.takeRequest()
        val queued = repo.offlineQueue()!!.snapshot().single()
        assertTrue(queued.willReplay)
        assertEquals(first.getHeader("Idempotency-Key"), queued.idempotencyKey)
        assertTrue(OfflineState.offline)
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse =
                MockResponse().setHeader("Content-Type", "application/json").setBody(
                    if (request.method == "POST") """{"id":"sleep-1","member_id":"mem-1","night_of":"2026-07-02"}""" else "[]")
        }
        OfflineState.markOnline()
        drainOfflineQueue(repo) {}
        drainOfflineQueue(repo) {}
        assertEquals(queued.idempotencyKey, server.takeRequest().getHeader("Idempotency-Key"))
        // A successful drain may refresh datasets too; it must never POST this capture twice.
        var extraPosts = 0
        while (true) {
            val request = server.takeRequest(100, java.util.concurrent.TimeUnit.MILLISECONDS) ?: break
            if (request.method == "POST") extraPosts++
        }
        assertEquals(0, extraPosts)
        assertFalse(repo.offlineQueue()!!.projectionSnapshot().single().willReplay)
    }

    @Test fun acceptedSleepKeepsItsCaptureIdentity() = runSessionIo {
        answer(200, "application/json", """{"id":"sleep-1","member_id":"mem-1","night_of":"2026-07-02"}""")
        answer(200, "application/json", "[]")
        repo.logSleep(FAMILY, SleepEntryCreate("mem-1", "2026-07-02"))
        val receipt = repo.offlineQueue()!!.projectionSnapshot().single()
        assertEquals("sleep-1", receipt.confirmedId)
        assertFalse(receipt.willReplay)
        assertEquals(server.takeRequest().getHeader("Idempotency-Key"), receipt.idempotencyKey)
    }

    @Test fun aValidationRefusalIsVisibleAndNeverReplayed() = runSessionIo {
        assertRefusal(422, """{"detail":[{"loc":["body","value"],"msg":"too large"}]}""")
    }

    @Test fun theApisOwnJson403IsVisibleAndNeverReplayed() = runSessionIo {
        assertRefusal(403, """{"detail":"You have read-only access to this family"}""")
    }

    private suspend fun assertRefusal(status: Int, body: String) {
        answer(status, "application/json", body)
        assertEquals(QuickLogOutcome.CAPTURED, repo.logMeasurement(FAMILY, reading, confirmOffline = false))
        val sentKey = requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)) { "The queued sender did not issue a request" }.getHeader("Idempotency-Key")
        awaitSender { repo.offlineQueue()!!.snapshot().single().failureStatus == status }
        val receipt = repo.offlineQueue()!!.snapshot().single()
        assertEquals(sentKey, receipt.idempotencyKey)
        assertEquals(status, receipt.failureStatus)
        assertFalse(receipt.willReplay)
        assertFalse(OfflineState.offline)
    }

    /**
     * A HEADLESS capture (the widget's tap-to-tick, the reminder's "✓ Taken") must not latch the
     * process offline. Nothing headless ever clears the flag: the recovery loop and the
     * connectivity monitor live in AppRoot, and a widget broadcast or a notification action runs in
     * a process that may never show a screen. So every later tap in that process was short-circuited
     * by KnownOfflineApi and queued without trying the network — "Saved offline" on a network that
     * worked — until the process died. The next headless tap must try the wire again.
     */
    @Test fun aHeadlessCaptureDoesNotLatchTheProcessOffline() = runSessionIo {
        answer(503, "text/html", "<html>503 Service Temporarily Unavailable</html>")
        answer(503, "text/html", "<html>503 Service Temporarily Unavailable</html>")
        val intake = SupplementIntakeCreate(taken_on = "2026-09-23", source = "manual")

        repeat(2) {
            assertEquals(
                QuickLogOutcome.CAPTURED,
                repo.logSupplementIntake(FAMILY, "sup-1", intake, confirmOffline = true, headless = true),
            )
            assertFalse("a headless capture must not mark the process offline", OfflineState.offline)
        }
        awaitSender { server.requestCount == 2 }
        assertEquals("the second headless tap must try the network, not short-circuit", 2, server.requestCount)
        assertEquals(2, repo.offlineQueue()!!.snapshot().size)
    }

    /** The other half of the rule, and why it is not keyed on `confirmOffline`: an in-app reading
     *  form asks for the toast too (logMeasurement's default), and there the latch is what spares
     *  the next write the deadline — the screen's recovery loop clears it. */
    @Test fun anInAppFormThatAsksForTheToastStillMarksTheAppOffline() = runSessionIo {
        answer(503, "text/html", "<html>503 Service Temporarily Unavailable</html>")

        assertEquals(QuickLogOutcome.CAPTURED, repo.logMeasurement(FAMILY, reading))
        awaitSender { OfflineState.offline }
        assertTrue("an in-app capture still marks the app known-offline", OfflineState.offline)
    }

    /** A canonical form passes its frozen attempt's key explicitly. Without a runner
     *  identity that key IS the capture's (sent, then queued under it); inside the keyed runner it
     *  must equal the runner's own key — a second identity is refused before any capture or HTTP.
     *  TWIN: QuickLogCaptureTests.swift testAnExplicitKeyIsTheCaptureKeyAndCannotContradictTheRunner. */
    @Test fun anExplicitKeyIsTheCaptureKeyAndCannotContradictTheRunner() = runSessionIo {
        answer(503, "text/html", "<html>503 Service Temporarily Unavailable</html>")
        assertEquals(QuickLogOutcome.CAPTURED,
            repo.logMeasurement(FAMILY, reading, confirmOffline = false, idempotencyKey = "explicit-key-0001"))
        assertEquals("explicit-key-0001", requireNotNull(server.takeRequest(5, TimeUnit.SECONDS)).getHeader("Idempotency-Key"))
        awaitSender { OfflineState.offline }
        val queue = repo.offlineQueue()!!
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        assertEquals("explicit-key-0001", queue.snapshot().single().idempotencyKey)
        queue.remove("explicit-key-0001")
        OfflineState.markOnline()
        val sentBefore = server.requestCount
        try {
            kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity("runner-key-0001")) {
                repo.logMeasurement(FAMILY, reading, confirmOffline = false, idempotencyKey = "other-key-0001")
            }
            org.junit.Assert.fail("an explicit key contradicting the runner's must not capture")
        } catch (_: kotlinx.coroutines.CancellationException) { }
        assertEquals(sentBefore, server.requestCount)
        assertTrue(queue.snapshot().isEmpty())
    }

    private companion object {
        const val FAMILY = "fam-capture"
    }
}
