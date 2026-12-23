package com.dossiermd.notify

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.HealthConnectFeatures
import androidx.health.connect.client.PermissionController
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.response.ReadRecordsResponse
import androidx.health.connect.client.units.Mass
import androidx.test.core.app.ApplicationProvider
import androidx.work.CoroutineWorker
import androidx.work.Data
import androidx.work.ForegroundUpdater
import androidx.work.ListenableWorker
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.ProgressUpdater
import androidx.work.WorkerFactory
import androidx.work.WorkerParameters
import androidx.work.impl.model.WorkSpec
import androidx.work.impl.utils.taskexecutor.WorkManagerTaskExecutor
import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.BackgroundJob
import com.dossiermd.data.BackgroundLevel
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.UsageOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Me
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.intervalMinutesFor
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.realApp
import com.dossiermd.ui.runSessionIo
import com.dossiermd.ui.testSession
import com.google.gson.Gson
import java.io.EOFException
import java.io.IOException
import java.lang.reflect.InvocationHandler
import java.lang.reflect.Proxy
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.time.Duration
import java.time.Instant
import java.util.UUID
import java.util.concurrent.Executor
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import javax.crypto.spec.SecretKeySpec
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * The periodic workers on a network that cannot reach DossierMD.
 *
 * A periodic worker that answers `Result.retry()` enters WorkManager's backoff, and a backed-off
 * spec is scheduled by the backoff INSTEAD of its period — `WorkSpec.calculateNextRunTime` checks
 * `isBackedOff` before `isPeriodic` — doubling from 30 s to the fixed 5-hour cap. The attempt count
 * lives in WorkManager's database, and `ExistingPeriodicWorkPolicy.UPDATE` (what `Reminders`
 * re-schedules with on every app start) copies it across, so a few hours of server outage left the
 * 15-minute CGM pull up to five hours out even after the user reopened the app.
 *
 * The workers are the real ones, run against a real repository over a fake API. The schedule is
 * WorkManager's own arithmetic (`WorkSpec.calculateNextRunTime` on the spec the production builder
 * produces); only the state transitions between runs are applied here, exactly as `WorkerWrapper`
 * applies them (`trySetRunning`, `rescheduleAndResolve`, `resetPeriodicAndResolve`), because
 * `work-testing` is not a dependency of this module.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class WorkerBackoffTest {
    @get:Rule val tmp = TemporaryFolder()
    private val apis = mutableListOf<FakeApi>()
    private val servers = mutableListOf<MockWebServer>()

    // `OfflineState` is a process-wide singleton, and whether a worker raises it is under test.
    @Before fun online() = OfflineState.markOnline()

    @After fun close() {
        OfflineState.markOnline()
        apis.forEach { runCatching { it.stop() } }
        servers.forEach { runCatching { it.shutdown() } }
        // The DataStore is per PROCESS: a session, a CGM connection or a widget snapshot left here
        // leaks into every class that runs after this one in the same fork.
        runBlocking {
            val tokens = TokenStore(ApplicationProvider.getApplicationContext<android.app.Application>())
            tokens.clearCgm()
            tokens.setScreenTimeEnabled(false)
            tokens.clearWidgetSnapshot()
            tokens.clearLastSync()
            tokens.setHealthFirstSyncStarted(false)
            tokens.clearHealthSourceId()
            tokens.setHealthGranted(false)
            tokens.clear()
        }
    }

    private fun fakeApi() = FakeApi().strict().also { apis += it }

    /** A signed-in repository whose server has gone away: the port is closed, so every request is
     *  refused — the "server offline" condition, on the real socket path. */
    private fun serverOffline(): DossierMDRepository {
        val api = fakeApi()
        val repo = api.repository()
        api.stop()
        return repo.also { signIn(it) }
    }

    /** A signed-in repository whose session reads answer, so a worker gets past `loadSession`. */
    private fun sessionAnswers(api: FakeApi, vault: OfflineVault? = null): DossierMDRepository {
        api.on("me", Gson().toJson(testSession().me))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()))
        return api.repository(vault).also { signIn(it) }
    }

    /** A signed-in repository whose server accepts each request and then closes the connection
     *  without answering — what a server or proxy does while it restarts. OkHttp reports it as
     *  "unexpected end of stream" over an `EOFException`. */
    private fun connectionDropped(): DossierMDRepository {
        val server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse =
                    MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
            }
        }
        servers += server
        val ctx: Context = ApplicationProvider.getApplicationContext()
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        return DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx)).also { signIn(it) }
    }

    private fun signIn(repo: DossierMDRepository) = runBlocking {
        repo.tokens.save(TokenPair("access", "refresh"))
    }

    /** What WorkManager would hand the worker. Only the task executor is touched (by
     *  `CoroutineWorker`'s constructor); `doWork` is then called directly, so the worker
     *  context and the factory are never used. */
    private fun params(runAttemptCount: Int, tags: List<String>): WorkerParameters {
        val direct = Executor { it.run() }
        return WorkerParameters(
            UUID.randomUUID(),
            Data.EMPTY,
            tags,
            WorkerParameters.RuntimeExtras(),
            runAttemptCount,
            0,
            direct,
            direct.asCoroutineDispatcher(),
            WorkManagerTaskExecutor(direct),
            object : WorkerFactory() {
                override fun createWorker(
                    appContext: Context,
                    workerClassName: String,
                    workerParameters: WorkerParameters,
                ): ListenableWorker? = null
            },
            ProgressUpdater { _, _, _ -> error("unused") },
            ForegroundUpdater { _, _, _ -> error("unused") },
        )
    }

    private fun runWorker(
        repo: DossierMDRepository,
        runAttemptCount: Int = 0,
        tags: List<String> = emptyList(),
        worker: (Context, WorkerParameters) -> CoroutineWorker,
    ): ListenableWorker.Result = runSessionIo(timeoutMs = 30_000) {
        worker(realApp(repo), params(runAttemptCount, tags)).doWork()
    }

    /**
     * Run a periodic spec [runs] times back to back, each run's Result applied the way
     * `WorkerWrapper` applies it, and return how far away WorkManager schedules the next run after
     * each one.
     */
    private fun gapsAfterConsecutiveRuns(
        intervalMinutes: Long,
        runs: Int,
        runOnce: (runAttemptCount: Int) -> ListenableWorker.Result,
    ): List<Long> {
        val request = PeriodicWorkRequestBuilder<CgmSyncWorker>(intervalMinutes, TimeUnit.MINUTES).build()
        val spec = WorkSpec(UUID.randomUUID().toString(), request.workSpec).apply { lastEnqueueTime = 0L }
        var now = spec.calculateNextRunTime()
        return List(runs) {
            val seen = spec.runAttemptCount
            spec.runAttemptCount++ // trySetRunning: counted when the run STARTS
            val result = runOnce(seen)
            spec.lastEnqueueTime = now
            if (result !is ListenableWorker.Result.Retry) {
                // resetPeriodicAndResolve — SUCCESS and FAILURE alike, for a periodic spec.
                spec.runAttemptCount = 0
                spec.periodCount++
            }
            val next = spec.calculateNextRunTime()
            (next - now).also { now = next }
        }
    }

    @Test
    fun aTransientFailureDoesNotDeferThePeriodBeyondItsInterval() {
        val repo = serverOffline()
        runBlocking { repo.tokens.saveCgmConnection("sealed", null, "mem-1", "pat-1") }
        val interval = intervalMinutesFor(BackgroundJob.CGM_SYNC, BackgroundLevel.BALANCED)

        // Twelve pulls in a row with the server down: a short afternoon's outage at a 15-minute
        // cadence, and enough for an exponential backoff to reach its 5-hour cap.
        val gaps = gapsAfterConsecutiveRuns(interval, runs = 12) { attempt ->
            runWorker(repo, attempt) { ctx, p -> CgmSyncWorker(ctx, p) }
        }

        gaps.forEachIndexed { i, gap ->
            assertTrue(
                "offline run #${i + 1} put the next CGM pull ${gap / 60_000} min away — beyond its " +
                    "$interval-minute period (gaps: ${gaps.map { it / 60_000 }} min)",
                gap <= TimeUnit.MINUTES.toMillis(interval),
            )
        }
    }

    @Test
    fun aBlipIsRetriedWithinAMinuteNotAPeriodLater() {
        // A two-second Wi-Fi handoff during the 3-hourly reminder tick. Waiting a whole period is
        // the right answer to an outage and the wrong one to a blip: it held that day's reminders
        // back three hours, where WorkManager's first retry used to come 30 s later.
        val repo = serverOffline()
        val interval = intervalMinutesFor(BackgroundJob.REMINDER_POLL, BackgroundLevel.BALANCED)

        val gaps = gapsAfterConsecutiveRuns(interval, runs = 6) { attempt ->
            runWorker(repo, attempt) { ctx, p -> ReminderWorker(ctx, p) }
        }

        val shown = gaps.map { "${it / 1_000}s" }
        assertTrue(
            "a failed reminder poll must be retried within a minute, not ${gaps.first() / 60_000} min later (gaps: $shown)",
            gaps.first() <= 60_000L,
        )
        gaps.forEach {
            assertTrue("no gap may exceed the $interval-minute period (gaps: $shown)", it <= TimeUnit.MINUTES.toMillis(interval))
        }
    }

    @Test
    fun aConnectionDroppedMidExchangeWaitsForThePeriodNotTheBackoffCap() {
        // "unexpected end of stream" is not one of the transport types `OfflinePolicy` knows, so
        // the unreachable gate reads it as DossierMD having answered — and the run kept
        // WorkManager's retry, climbing to the 5-hour cap during a restart like any other.
        val repo = connectionDropped()
        runBlocking { repo.tokens.saveCgmConnection("sealed", null, "mem-1", "pat-1") }
        val interval = intervalMinutesFor(BackgroundJob.CGM_SYNC, BackgroundLevel.BALANCED)

        val gaps = gapsAfterConsecutiveRuns(interval, runs = 8) { attempt ->
            runWorker(repo, attempt) { ctx, p -> CgmSyncWorker(ctx, p) }
        }

        gaps.forEachIndexed { i, gap ->
            assertTrue(
                "dropped-connection run #${i + 1} put the next CGM pull ${gap / 60_000} min away — beyond " +
                    "its $interval-minute period (gaps: ${gaps.map { it / 60_000 }} min)",
                gap <= TimeUnit.MINUTES.toMillis(interval),
            )
        }
    }

    @Test
    fun theOtherPeriodicWorkersWaitForTheirPeriodWhenTheServerIsDown() {
        // Each run here has already spent its quick retries, so its answer decides whether the
        // spec goes back to its period or on up the backoff.
        val repo = serverOffline()
        runBlocking { repo.tokens.setScreenTimeEnabled(true) }

        assertTrue(
            "a refused connection must not put the reminder poll into backoff",
            runWorker(repo, QUICK_RETRIES) { ctx, p -> ReminderWorker(ctx, p) } is ListenableWorker.Result.Success,
        )
        assertTrue(
            "a refused connection must not put the screen-time sync into backoff",
            runWorker(repo, QUICK_RETRIES) { ctx, p -> ScreenTimeSyncWorker(ctx, p) } is ListenableWorker.Result.Success,
        )

        // A proxy answering 503 while the API behind it restarts is the same condition.
        val proxy = fakeApi()
        val behindProxy = sessionAnswers(proxy)
        proxy.on("me", "<html>Service Unavailable</html>", statusCode = 503)
        assertTrue(
            "a proxy's 503 must not put the reminder poll into backoff",
            runWorker(behindProxy, QUICK_RETRIES) { ctx, p -> ReminderWorker(ctx, p) } is ListenableWorker.Result.Success,
        )
    }

    @Test
    fun aFailedFeedFetchIsNeverAnsweredFromTheVaultOrWrittenToTheWidget() {
        // Wired with a vault, as production is — so `repo.api` is the offline read-fallback, which
        // answers a 502 on a vaulted read from the snapshot AND marks the process offline. That is
        // right for a screen. For this headless poll it posted reminders from a stale snapshot,
        // rebuilt the widgets from it, and raised a process-wide offline flag that, with no screen
        // and so no recovery loop, nothing would ever clear — leaving every later background
        // write (the CGM broadcast flush among them) short-circuited on a network that was fine.
        val api = fakeApi()
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.apply {
            setActiveScope(testSession().me.id, FAMILY_ID)
            write(testSession().me.id, FAMILY_ID, VaultDatasets.NOTIFICATIONS, """[{"id":"n-saved"}]""")
        }
        val repo = sessionAnswers(api, vault)
        api.on("families/$FAMILY_ID/notifications", "<html>Bad Gateway</html>", statusCode = 502)
        val cached = """{"familyId":"$FAMILY_ID","marker":"last good snapshot"}"""
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }

        runWorker(repo) { ctx, p -> ReminderWorker(ctx, p) }

        assertFalse("a headless poll must never mark the app offline", OfflineState.offline)
        // The essential half: `refreshWidget` turns every failed read into an empty list, so a
        // run that reached it during an outage would replace the last good snapshot with nothing.
        assertEquals("a failed run must leave the widget snapshot alone", cached, runBlocking { repo.tokens.widgetSnapshot() })
    }

    @Test
    fun anApiRejectionKeepsItsRetry() {
        // DossierMD itself refusing the session (a JSON 401) is not a transient failure; its
        // handling is out of this fix's scope and must not change.
        val api = fakeApi()
        val repo = sessionAnswers(api)
        api.on("me", """{"detail":"Not authenticated"}""", statusCode = 401)

        // Past the quick retries too, or this would pass for any failure.
        assertTrue(
            "a JSON 401 from the API keeps its retry",
            runWorker(repo, QUICK_RETRIES) { ctx, p -> ReminderWorker(ctx, p) } is ListenableWorker.Result.Retry,
        )
    }

    @Test
    fun aOneOffPollKeepsItsRetry() {
        // `pollNow`'s one-shot shares ReminderWorker but has no period to fall back on, and the
        // next app open REPLACES it (attempt count and all) — so it keeps WorkManager's retry.
        val repo = serverOffline()

        assertTrue(
            "the one-off poll keeps its retry",
            runWorker(repo, QUICK_RETRIES, tags = listOf(Reminders.ONESHOT)) { ctx, p -> ReminderWorker(ctx, p) }
                is ListenableWorker.Result.Retry,
        )
    }

    /** The rule every periodic worker shares; [healthSyncFailedRunsWaitForThePeriod] drives
     *  `HealthSyncWorker` to both of its call sites. */
    @Test
    fun aPeriodicRunRetriesTwiceThenWaitsForItsPeriod() {
        fun http(code: Int, contentType: String, body: String = "") =
            HttpException(Response.error<Any>(code, body.toResponseBody(contentType.toMediaType())))
        val failures = listOf(
            ConnectException("Connection refused"),
            UnknownHostException("api.example"),
            SocketTimeoutException("timeout"),
            http(502, "text/html", "<html>Bad Gateway</html>"),
            // A captive portal or WAF block page, not DossierMD.
            http(403, "text/html", "<html>Sign in to Wi-Fi</html>"),
            // A restarting server dropping the connection: not a transport type to OfflinePolicy.
            IOException("unexpected end of stream on http://api.example/...", EOFException("\\n not found: limit=0")),
            http(422, "application/json", """{"detail":"bad"}"""),
            IllegalStateException("no personal record to sync into"),
        )
        failures.forEach {
            for (attempt in 0 until QUICK_RETRIES) {
                assertTrue("$it is retried on attempt $attempt", failedRun(it, attempt) is ListenableWorker.Result.Retry)
            }
            assertTrue("$it then waits for the period", failedRun(it, QUICK_RETRIES) is ListenableWorker.Result.Success)
            assertTrue("$it keeps a one-off run's retry", failedRun(it, QUICK_RETRIES, periodic = false) is ListenableWorker.Result.Retry)
        }
        // DossierMD refusing the session keeps WorkManager's retry however many runs it has taken.
        val rejection = http(401, "application/json", """{"detail":"Not authenticated"}""")
        assertTrue(failedRun(rejection, QUICK_RETRIES + 5) is ListenableWorker.Result.Retry)
        assertThrows(CancellationException::class.java) { failedRun(CancellationException("stopped"), 0) }
    }

    /**
     * An API whose session reads answer in-process and whose feed read never answers — a trickling
     * proxy or a DNS black hole, which the main client (no call timeout) would wait on until
     * WorkManager stopped the run at 10 minutes. The session reads answer in-process, so only the
     * selected read stalls. Use real time: session loading crosses IO and Main, and a virtual
     * clock can expire its deadline before those real dispatchers finish publishing.
     */
    private fun stallingApi(stallMe: Boolean, feedCalled: AtomicBoolean): ApiService =
        object : ApiService by fakeApi().service() {
            override suspend fun me(): Me = if (stallMe) awaitCancellation() else testSession().me
            override suspend fun members(familyId: String) =
                listOf(MemberDto("mem-1", "Robert", is_self = true))
            override suspend fun featureFlags(familyId: String?): Map<String, Boolean> = emptyMap()
            override suspend fun usage(familyId: String) = UsageOut()
            override suspend fun notifications(familyId: String): List<NotificationOut> {
                feedCalled.set(true)
                awaitCancellation()
            }
        }

    @Test
    fun aStalledFeedEndsTheRunAtTheReadDeadline() {
        val ctx: Context = ApplicationProvider.getApplicationContext()
        for (stallMe in listOf(false, true)) {
            val feedCalled = AtomicBoolean(false)
            val repo = DossierMDRepository(stallingApi(stallMe, feedCalled), TokenStore(ctx), HealthConnectManager(ctx))
                .also { signIn(it) }
            val stalled = if (stallMe) "/me" else "the notification feed"
            // A real-time bound on the test itself, so an unbounded read fails here instead of hanging.
            runSessionIo(timeoutMs = 30_000) {
                val started = System.nanoTime()
                val result = ReminderWorker(realApp(repo), params(0, emptyList())).doWork()
                val elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)
                assertTrue(
                    "a stalled $stalled must end the run through failedRun (Retry at attempt 0), got $result",
                    result is ListenableWorker.Result.Retry,
                )
                assertTrue(
                    "the run must end at the read deadline, not before ($elapsedMs ms)",
                    elapsedMs >= OfflinePolicy.READ_DEADLINE_MS,
                )
            }
            assertEquals("the feed is read only once the session answered", !stallMe, feedCalled.get())
        }
    }

    /** A granted Health Connect client holding one weight reading, installed the way
     *  `HeadlessWriterRawApiTest` installs its own. */
    private fun grantHealthConnect(
        repo: DossierMDRepository,
        granted: Set<String>? = null,
        backgroundAvailable: Boolean = true,
        permissionFailure: Throwable? = null,
    ) {
        val weighedAt = Instant.now().minus(Duration.ofDays(2))
        val permissions = InvocationHandler { _, method, _ ->
            when (method.name) {
                "getGrantedPermissions" -> {
                    permissionFailure?.let { throw it }
                    granted ?: repo.health.permissions
                }
                "toString" -> "FakePermissionController"
                "hashCode" -> 0
                "equals" -> false
                else -> throw UnsupportedOperationException(method.name)
            }
        }
        val controller = Proxy.newProxyInstance(
            PermissionController::class.java.classLoader, arrayOf(PermissionController::class.java), permissions,
        ) as PermissionController
        val handler = InvocationHandler { _, method, args ->
            when (method.name) {
                "getPermissionController" -> controller
                "getFeatures" -> Proxy.newProxyInstance(
                    HealthConnectFeatures::class.java.classLoader, arrayOf(HealthConnectFeatures::class.java),
                ) { _, _, _ ->
                    if (backgroundAvailable) HealthConnectFeatures.FEATURE_STATUS_AVAILABLE
                    else HealthConnectFeatures.FEATURE_STATUS_UNAVAILABLE
                }
                "readRecords" -> {
                    val records: List<Record> = when ((args!![0] as ReadRecordsRequest<*>).recordType) {
                        WeightRecord::class ->
                            listOf(WeightRecord(weighedAt, null, Mass.kilograms(70.0), Metadata.manualEntry()))
                        else -> emptyList()
                    }
                    ReadRecordsResponse::class.java.getConstructor(List::class.java, String::class.java)
                        .newInstance(records, null)
                }
                "toString" -> "FakeHealthConnect"
                "hashCode" -> 0
                "equals" -> false
                else -> throw UnsupportedOperationException(method.name)
            }
        }
        val client = Proxy.newProxyInstance(
            HealthConnectClient::class.java.classLoader, arrayOf(HealthConnectClient::class.java), handler,
        ) as HealthConnectClient
        HealthConnectManager::class.java.getDeclaredField("client\$delegate")
            .apply { isAccessible = true }
            .set(repo.health, lazyOf(client))
    }

    @Test fun partialReadAccessDoesNotDisarmLossDetectionWithoutBackgroundAccess() = runBlocking {
        val repo = sessionAnswers(fakeApi())
        grantHealthConnect(repo, granted = setOf(HealthPermission.getReadPermission(WeightRecord::class)))
        repo.tokens.setHealthGranted(true)
        assertTrue(runWorker(repo) { ctx, p -> HealthSyncWorker(ctx, p) } is ListenableWorker.Result.Success)
        assertTrue("partial access must not post access-lost or disarm detection", repo.tokens.healthGranted())
    }

    @Test fun missingBackgroundFeatureDoesNotReportAccessLostOrLoadSession() = runBlocking {
        val api = fakeApi()
        val repo = sessionAnswers(api)
        grantHealthConnect(repo, backgroundAvailable = false)
        repo.tokens.setHealthGranted(true)
        assertTrue(runWorker(repo) { ctx, p -> HealthSyncWorker(ctx, p) } is ListenableWorker.Result.Success)
        assertTrue(repo.tokens.healthGranted())
        assertTrue("background reads must not run without the feature", api.requests.isEmpty())
    }

    @Test fun onlyLosingAllReadableTypesDisarmsAccessLossDetection() = runBlocking {
        val repo = sessionAnswers(fakeApi())
        grantHealthConnect(repo, granted = setOf(HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY))
        repo.tokens.setHealthGranted(true)
        runWorker(repo) { ctx, p -> HealthSyncWorker(ctx, p) }
        assertTrue(!repo.tokens.healthGranted())
    }

    @Test fun failedReadAccessCheckDoesNotDisarmLossDetection() = runBlocking {
        val repo = sessionAnswers(fakeApi())
        grantHealthConnect(repo, permissionFailure = IOException("Health Connect unavailable"))
        repo.tokens.setHealthGranted(true)
        runWorker(repo) { ctx, p -> HealthSyncWorker(ctx, p) }
        assertTrue(repo.tokens.healthGranted())
    }

    @Test
    fun healthSyncFailedRunsWaitForThePeriod() {
        fun assertWaitsForThePeriod(site: String, repo: DossierMDRepository) {
            runBlocking {
                repo.tokens.clearLastSync()
                repo.tokens.setHealthFirstSyncStarted(false)
                repo.tokens.clearHealthSourceId()
            }
            assertTrue(
                "a 503 on $site is retried on the first attempt",
                runWorker(repo, 0) { ctx, p -> HealthSyncWorker(ctx, p) } is ListenableWorker.Result.Retry,
            )
            assertTrue(
                "a 503 on $site then waits for the period",
                runWorker(repo, QUICK_RETRIES) { ctx, p -> HealthSyncWorker(ctx, p) } is ListenableWorker.Result.Success,
            )
        }

        // The loadSession site.
        val meDown = fakeApi()
        val repoMeDown = sessionAnswers(meDown).also { grantHealthConnect(it) }
        meDown.on("me", "<html>Service Unavailable</html>", statusCode = 503)
        assertWaitsForThePeriod("/me", repoMeDown)
        assertTrue(
            "the /me case must have reached the network (requests: ${meDown.requests})",
            meDown.requests.contains("GET me"),
        )

        // The syncHealth site: the session answers, the upload does not.
        val batchDown = fakeApi()
        val repoBatchDown = sessionAnswers(batchDown).also { grantHealthConnect(it) }
        batchDown.on("families/$FAMILY_ID/health-sources", "[]")
            .onMethod(
                "families/$FAMILY_ID/health-sources", "POST",
                """{"id":"src-9","member_id":"mem-1","kind":"google_health","label":"Android · Health Connect"}""",
                201,
            )
            .onMethod("families/$FAMILY_ID/measurements/batch", "POST", "<html>Service Unavailable</html>", 503)
        assertWaitsForThePeriod("the measurements batch", repoBatchDown)
        assertTrue(
            "the batch case must have reached the upload (requests: ${batchDown.requests})",
            batchDown.requests.contains("POST families/$FAMILY_ID/measurements/batch"),
        )
    }
}
