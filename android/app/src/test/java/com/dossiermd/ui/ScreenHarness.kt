package com.dossiermd.ui

import android.content.Context
import android.content.ContextWrapper
import android.content.res.Configuration
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.MutableState
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.ComposeTimeoutException
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.hasProgressBarRangeInfo
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AppGson
import com.dossiermd.DossierMDApp
import com.dossiermd.SCREENSHOT_CHANGE_THRESHOLD
import com.dossiermd.awaitWithTimeout
import com.dossiermd.runBlockingWithTimeout
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Me
import com.dossiermd.data.Session
import com.dossiermd.data.TokenStore
import com.dossiermd.data.TokenPair
import com.dossiermd.data.UnitDto
import com.dossiermd.data.UsageOut
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.design.LocalScreenBelow
import com.dossiermd.ui.design.LocalScreenTrailing
import com.dossiermd.ui.design.READ_LOADING_TAG
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.github.takahirom.roborazzi.RoborazziOptions
import com.github.takahirom.roborazzi.captureRoboImage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.Job
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertTrue
import org.robolectric.RuntimeEnvironment
import org.robolectric.shadows.ShadowLooper
import org.robolectric.util.ReflectionHelpers
import org.robolectric.util.ReflectionHelpers.ClassParameter
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * The shared machinery behind the real-screen captures.
 *
 * `RealScreenScreenshotTest` established the recipe — a `MockWebServer` behind a real Retrofit
 * [ApiService] and a real [DossierMDRepository], so a capture depicts what the screen itself drew
 * from bytes on the wire rather than what a fixture composable was handed. This file is that recipe
 * extracted, because a second and third suite copying it would be three places to fix when the
 * repository gains a constructor parameter. The original file is deliberately left untouched.
 *
 * Three things here are new relative to that first suite, and each exists for something it could
 * not do:
 *
 *  * [testViewModel] hands a screen that takes a `MainViewModel` a real one, so Home, Measurements,
 *    Documents and the person detail are reachable at all. See its own note, and [realApp]'s.
 *  * [renderScreen] resizes the EMULATED DEVICE, not only the composition's `Configuration`.
 *    Without that the window stays at Robolectric's 320x470dp default and every capture is
 *    silently cropped to it — which is what the earlier goldens are.
 *  * [captureDialog] captures a dialog, which composes into a window of its own.
 */

/** How every capture is compared with its golden; see [SCREENSHOT_CHANGE_THRESHOLD]. */
val SCREENSHOT_OPTIONS = RoborazziOptions(
    compareOptions = RoborazziOptions.CompareOptions(changeThreshold = SCREENSHOT_CHANGE_THRESHOLD),
)

/** Exact comparison for deterministic captures used to prove a corrected baseline is unchanged. */
val EXACT_SCREENSHOT_OPTIONS = RoborazziOptions(
    compareOptions = RoborazziOptions.CompareOptions(changeThreshold = 0f),
)

const val PHONE_WIDTH_DP = 412
const val PHONE_HEIGHT_DP = 900

/** The family every fixture in these suites belongs to. */
const val FAMILY_ID = "fam-1"

/**
 * A fake DossierMD API.
 *
 * Routes are keyed on the request PATH, never on order: a screen fires several `load(...)` blocks
 * concurrently and the completion order is undefined, so a queue of canned responses would hand the
 * members list to the wrong caller about half the time. Anything unmatched answers an empty JSON
 * array with a 200 by default, preserving legacy fixture behavior. New reference-parity fixtures
 * should opt into strict() and assertNoUnmatchedRequests() after their real readiness checks.
 */
class FakeApi {
    init { current = this; FakeApiIdling.track(this) }
    companion object {
        /** The most recently created fake, so a timeout can say which requests it served. */
        @Volatile var current: FakeApi? = null
        fun recentRequests(): String = current?.requests?.toList()?.takeLast(30)?.joinToString(", ").orEmpty()
        private const val CALL_HEADER = "X-FakeApi-Call"
    }

    /** Real time every response waits before it is dispatched, NOT counted as a deliberate hold: a
     *  starved CI machine, for the regression test that pins [FakeApiIdling]. */
    @Volatile internal var serverLatencyMs = 0L

    // In-flight bookkeeping for [FakeApiIdling]. A call is pending from enqueue until OkHttp's dispatcher
    // finishes it, which is AFTER Retrofit has resumed the waiting coroutine. A call the fixture holds on
    // purpose (a body delay, or a custom handler that may block) is exempt from the moment the server sees it.
    private val dispatchers = java.util.concurrent.CopyOnWriteArrayList<okhttp3.Dispatcher>()
    private val callsById = java.util.concurrent.ConcurrentHashMap<String, okhttp3.Call>()
    private val idsByCall = java.util.concurrent.ConcurrentHashMap<okhttp3.Call, String>()
    private val heldCalls: MutableSet<okhttp3.Call> = java.util.concurrent.ConcurrentHashMap.newKeySet()
    private val callSequence = java.util.concurrent.atomic.AtomicLong()

    /** True when every call this fake's clients started has been answered and delivered, except the held ones. */
    internal fun answeredAllButHeld(): Boolean =
        dispatchers.sumOf { it.runningCallsCount() + it.queuedCallsCount() } <= heldCalls.size

    private fun markHeld(request: RecordedRequest) {
        request.getHeader(CALL_HEADER)?.let(callsById::get)?.let(heldCalls::add)
    }

    /** A form locks its fields while it saves, which takes the focus off them. A refusal that beats the frame that
     *  locks them leaves the focus ring on, so a capture of the refused form would depend on the machine's speed. */
    private fun letTheFormLock() = Thread.sleep(100)

    private fun trackedClient(): okhttp3.OkHttpClient = okhttp3.OkHttpClient.Builder()
        // OkHttp's 10 s default fails every read at once ("Couldn't reach DossierMD") when a busy machine
        // stalls that long. The screens' own deadlines are what a test may want to reach, not this one.
        .readTimeout(60, java.util.concurrent.TimeUnit.SECONDS)
        .addInterceptor { chain ->
            val id = callSequence.incrementAndGet().toString()
            callsById[id] = chain.call()
            idsByCall[chain.call()] = id
            chain.proceed(chain.request().newBuilder().header(CALL_HEADER, id).build())
        }
        .eventListener(object : okhttp3.EventListener() {
            private fun forget(call: okhttp3.Call) {
                heldCalls.remove(call)
                idsByCall.remove(call)?.let(callsById::remove)
            }
            override fun callEnd(call: okhttp3.Call) = forget(call)
            override fun callFailed(call: okhttp3.Call, ioe: java.io.IOException) = forget(call)
        })
        .build()
        .also { dispatchers += it.dispatcher }

    @Volatile private var strictMatching = false
    /** Missing fixture matches, in request order; no query values, bodies or headers are included. */
    val unmatchedRequests = java.util.concurrent.ConcurrentLinkedQueue<String>()

    /** Opt in before creating a repository/service: unmatched requests return explicit HTTP501 JSON.
     * Existing on/onQuery path fallback and onMethod precedence remain unchanged. */
    fun strict() = apply { strictMatching = true }

    /** Call after meaningful UI/network readiness; a passing assertion is not a visual approval. */
    fun assertNoUnmatchedRequests() {
        org.junit.Assert.assertTrue("Unmatched FakeApi requests: ${unmatchedRequests.joinToString()}", unmatchedRequests.isEmpty())
    }

    private val routes = java.util.concurrent.ConcurrentHashMap<String, String>()
    private val binaryRoutes = java.util.concurrent.ConcurrentHashMap<String, ByteArray>()
    val requestUrls = java.util.concurrent.ConcurrentLinkedQueue<String>()
    private val methodRoutes = java.util.concurrent.ConcurrentHashMap<Pair<String, String>, String>()
    private val methodResponseCodes = java.util.concurrent.ConcurrentHashMap<Pair<String, String>, Int>()
    private val methodResponseDelays = java.util.concurrent.ConcurrentHashMap<Pair<String, String>, Long>()
    val requestBodies = java.util.concurrent.ConcurrentLinkedQueue<Triple<String, String, String>>()
    val requestIdempotencyKeys = java.util.concurrent.ConcurrentLinkedQueue<Pair<String, String>>()
    private val lostResponses = java.util.concurrent.ConcurrentHashMap<Pair<String, String>, java.util.concurrent.atomic.AtomicInteger>()

    /**
     * The next [times] [method] requests to [path] reach the server - recorded with their body and
     * Idempotency-Key, as a server that committed them would - and are then answered 504, the way a
     * gateway that timed out after the origin committed does. The client cannot tell whether the
     * write landed. Wire-level on purpose: wrapping one `ApiService` method misses the other
     * overload of the same endpoint (the typed body vs the frozen `RequestBody` a retained attempt
     * dispatches), and a dropped connection is silently re-sent by OkHttp.
     */
    fun loseResponses(path: String, method: String = "POST", times: Int = 1) = apply {
        lostResponses.getOrPut(method.uppercase() to path) { java.util.concurrent.atomic.AtomicInteger() }.addAndGet(times)
    }

    fun onMethod(
        path: String,
        method: String,
        body: String,
        statusCode: Int? = null,
        bodyDelayMs: Long? = null,
    ) = apply {
        val key = method.uppercase() to path
        methodRoutes[key] = body
        statusCode?.let { methodResponseCodes[key] = it }
        bodyDelayMs?.let { methodResponseDelays[key] = it }
    }
    private val responseDelays = java.util.concurrent.ConcurrentHashMap<String, Long>()
    private val responseCodes = java.util.concurrent.ConcurrentHashMap<String, Int>()
    private val responseContentTypes = java.util.concurrent.ConcurrentHashMap<String, String>()
    val requests = java.util.concurrent.ConcurrentLinkedQueue<String>()
    private class QueryRoute(val path: String, val query: Map<String, String>, val body: String, val nextCursor: String?)
    private val queryRoutes = java.util.concurrent.CopyOnWriteArrayList<QueryRoute>()

    /**
     * Match selected query fields, leaving unrelated paging/ordering fields unconstrained; the last
     * match wins. [nextCursor] makes the answer a history page with an older page behind it.
     */
    fun onQuery(path: String, query: Map<String, String>, body: String, nextCursor: String? = null) = apply {
        queryRoutes.add(QueryRoute(path, query.toMap(), body, nextCursor))
    }
    /** Answers a family's readings as the server does: all of them, or those of the metric asked for. */
    fun onReadings(familyId: String, body: String) = apply {
        val path = "families/$familyId/measurements"
        val rows = com.google.gson.JsonParser.parseString(canonicalReadingsJson(body)).asJsonArray
        on(path, rows.toString())
        for (metric in listOf("weight", "height", "head_circumference", "bmi")) {
            onQuery(path, mapOf("metric_type" to metric), rows.filter { it.asJsonObject["metric_type"].asString == metric }.toString())
        }
    }
    private val server = MockWebServer()
    private val methodHandlers = java.util.concurrent.ConcurrentHashMap<Pair<String, String>, (RecordedRequest) -> MockResponse>()

    fun onMethodResponse(path: String, method: String, respond: (RecordedRequest) -> MockResponse) = apply {
        methodHandlers[method to path] = respond
    }

    /** Answer [path] (a raw Retrofit path, e.g. `families/fam-1/members`) with [body]. */
    fun on(path: String, body: String, statusCode: Int = 200, bodyDelayMs: Long = 0, contentType: String = "application/json") = apply {
        binaryRoutes.remove(path)
        routes[path] = body
        responseCodes[path] = statusCode
        responseContentTypes[path] = contentType
        responseDelays[path] = bodyDelayMs
    }

    fun onBytes(path: String, bytes: ByteArray, statusCode: Int = 200) = apply {
        binaryRoutes[path] = bytes.copyOf()
        responseCodes[path] = statusCode
        responseDelays[path] = 0L
    }

    init {
        // Set BEFORE the first `url(...)` call, which is what starts the server: MockWebServer's
        // default dispatcher serves a QUEUE, so an unset dispatcher makes every screen hang on a
        // response that was never enqueued.
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                serverLatencyMs.takeIf { it > 0 }?.let(Thread::sleep)
                val path = request.path.orEmpty().substringBefore('?').trimStart('/')
                requests.add("${request.method} $path")
                request.getHeader("Idempotency-Key")?.let { requestIdempotencyKeys.add(path to it) }
                request.requestUrl?.let { requestUrls.add(it.toString()) }
                requestBodies.add(Triple(request.method.orEmpty(), path, request.body.clone().readUtf8()))
                // A small history's index IS its readings: without an index of its own, a fixture's
                // `measurements` answer (its status and delay too) serves both.
                if (path.endsWith("/measurements/index") && !routes.containsKey(path) &&
                    !methodHandlers.containsKey("GET" to path) && !methodRoutes.containsKey("GET" to path)) {
                    val response = respond(request, path.removeSuffix("/index"))
                    val body = response.getBody()?.readUtf8().orEmpty()
                    return response.setBody(if (body.startsWith("[")) """{"complete":true,"readings":$body}""" else body)
                }
                // The newest reading of each series: the picker takes a whole small history as well.
                if (path.endsWith("/measurements/latest") && !routes.containsKey(path) &&
                    !methodHandlers.containsKey("GET" to path) && !methodRoutes.containsKey("GET" to path)) {
                    return respond(request, path.removeSuffix("/latest"))
                }
                return respond(request, path)
            }

            private fun respond(request: RecordedRequest, path: String): MockResponse {
                val methodKey = request.method.orEmpty() to path
                lostResponses[methodKey]?.let { left ->
                    if (left.getAndUpdate { if (it > 0) it - 1 else 0 } > 0) {
                        letTheFormLock()
                        return MockResponse().setResponseCode(504)
                    }
                }
                methodHandlers[methodKey]?.let { markHeld(request); return it(request) }
                val queryRoute = queryRoutes.lastOrNull { route ->
                    route.path == path && route.query.all { (key, value) -> request.requestUrl?.queryParameter(key) == value }
                }
                val matchedBody = methodRoutes[methodKey] ?: queryRoute?.body ?: routes[path]
                val binary = binaryRoutes[path]
                if (matchedBody == null && binary == null) {
                    unmatchedRequests.add("${request.method.orEmpty()} $path")
                    if (strictMatching) return MockResponse().setResponseCode(501)
                        .setHeader("Content-Type", "application/json")
                        .setBody("""{"detail":"Unmatched FakeApi request. Configure this fixture explicitly."}""")
                }
                val body = matchedBody ?: "[]"
                val bodyDelay = methodResponseDelays[methodKey] ?: responseDelays[path] ?: 0
                if (bodyDelay > 0) markHeld(request)
                val status = methodResponseCodes[methodKey] ?: responseCodes[path] ?: 200
                if (status >= 400 && request.method != "GET") letTheFormLock()
                val response = MockResponse()
                    .setResponseCode(status)
                    .setBodyDelay(bodyDelay, java.util.concurrent.TimeUnit.MILLISECONDS)
                    .setHeader("Content-Type", if (binary == null) responseContentTypes[path] ?: "application/json" else "application/octet-stream")
                queryRoute?.nextCursor?.let { response.setHeader(com.dossiermd.data.NEXT_CURSOR_HEADER, it) }
                return if (binary == null) response.setBody(body) else response.setBody(okio.Buffer().write(binary))
            }
        }
        // The shell of a login without keys asks for them, whatever page the test is about.
        on("auth/vault-keys", """{"user_id":"user-1","has_secret_key":false,"family_keys":[],"vault_epoch":{}}""")
    }

    val baseUrl: String get() = server.url("/").toString()

    fun stop() {
        FakeApiIdling.untrack(this)
        server.shutdown()
    }

    /** A [client] the caller supplies keeps its own behaviour and is not tracked by [FakeApiIdling]. */
    fun service(client: okhttp3.OkHttpClient? = null): ApiService = Retrofit.Builder()
        .baseUrl(server.url("/"))
        .client(client ?: trackedClient())
        .addConverterFactory(GsonConverterFactory.create(AppGson))
        .build()
        .create(ApiService::class.java)

    /** Custom service wrappers must also send the dedicated refresh transport to this fixture. */
    fun refreshClients(tokens: TokenStore) = com.dossiermd.data.Network.build(tokens, server.url("/").toString())

    /**
     * A real repository over this fake API.
     *
     * Reads use the supplied fixture service; refresh uses `Network.build`'s dedicated client
     * against this same local server. The vault and CGM parameters stay defaulted, so `repo.api`
     * is a plain pass-through and a screen reads exactly what was sent.
     */
    fun repository(vault: com.dossiermd.data.offline.OfflineVault? = null, client: okhttp3.OkHttpClient? = null): DossierMDRepository {
        val ctx: Context = RuntimeEnvironment.getApplication()
        val tokens = TokenStore(ctx, apiBase = { server.url("/").toString() })
        return DossierMDRepository(service(client), tokens, HealthConnectManager(ctx), vault = vault,
            refreshClients = refreshClients(tokens)).also { SessionHarnessCleanupRule.own(it) }
    }

    /** HTTP/session regressions need the real bearer interceptor and refresh authenticator too. */
    fun authenticatedRepository(vault: com.dossiermd.data.offline.OfflineVault): DossierMDRepository {
        val ctx: Context = RuntimeEnvironment.getApplication()
        val tokens = TokenStore(ctx, apiBase = { server.url("/").toString() })
        val clients = com.dossiermd.data.Network.build(tokens, server.url("/").toString())
        return DossierMDRepository(clients.service, tokens, HealthConnectManager(ctx),
            vault = vault, refreshClients = clients).also { SessionHarnessCleanupRule.own(it) }
    }
}

/**
 * Whether the fake API still owes a test an answer, so the shared waits can keep the screens' deadlines
 * honest.
 *
 * A read or write launched from a composition runs its `withTimeout` (READ 20 s, WRITE 6 s, SESSION
 * 4 s) on the test's VIRTUAL clock, and Compose's `waitUntil` advances that clock a 16 ms frame per
 * 10 ms poll — about 1.6x real time — while the localhost round trip takes REAL time. On a loaded CI
 * runner a write's 6 s deadline fired after ~4 s real with its answer still on the way, so the screen
 * said "Queued" or "could not be loaded", and captures ran before a screen's other reads had landed.
 * [awaitText] and [waitUntilShowing] (via [waitUntilAnswered]) therefore skip that tick while a call
 * is in flight, and the capture helpers first wait for every call to be answered. Deliberate holds (a
 * body delay, a custom handler) are exempt, so a test can still drive a deadline against one. Pinned by
 * `FakeApiIdlingTest`. A test's own `compose.waitUntil` keeps the old clock.
 *
 * Deliberately NOT an Espresso idling resource: blocking every `waitForIdle` on the network also
 * reorders a response ahead of a state write the test made, and moved assertions that observe a
 * screen before its reads land (four classes in a sample of ~120 broke).
 */
internal object FakeApiIdling {
    private val apis = java.util.concurrent.CopyOnWriteArraySet<FakeApi>()

    fun track(api: FakeApi) { apis += api }

    fun untrack(api: FakeApi) { apis -= api }

    /** No fake API has an unanswered call that is not a deliberate hold. */
    fun idle() = apis.all { it.answeredAllButHeld() }
}

/**
 * Compose's [ComposeContentTestRule.waitUntil] without its own clock tick while the fake API is
 * answering (see [FakeApiIdling]). `waitUntil` advances the virtual clock one frame per poll whatever
 * happens; this skips that tick while an unheld call is in flight. Recomposition still runs through
 * the condition's own idle waits, so a screen is still seen before its reads land. A test that turned
 * auto-advance off keeps its own clock.
 */
fun ComposeContentTestRule.waitUntilAnswered(timeoutMillis: Long, condition: () -> Boolean) {
    val deadline = System.nanoTime() + timeoutMillis * 1_000_000
    while (!condition()) {
        if (System.nanoTime() > deadline) {
            throw ComposeTimeoutException("Condition still not satisfied after $timeoutMillis ms")
        }
        if (mainClock.autoAdvance && FakeApiIdling.idle()) mainClock.advanceTimeByFrame()
        Thread.sleep(10)
    }
}

/** Every unheld fake-API call answered and its result composed, including the reads it started. The
 *  capture helpers call it; call it before acting on a screen whose other reads would reset the action. */
fun ComposeContentTestRule.settleFakeApi() {
    // A read that opens the vault first is on an IO thread between two calls, where nothing here sees
    // it, so one idle look is not enough: the API has to stay idle for a moment.
    var quiet = 0
    repeat(40) {
        waitUntilShowing(20_000) { FakeApiIdling.idle() }
        waitForIdle()
        quiet = if (FakeApiIdling.idle()) quiet + 1 else 0
        if (quiet == 4) return
        Thread.sleep(10)
    }
}

/** Successful empty reads for the Profile assessment card; its catalogue is an object, not `[]`. */
fun FakeApi.withEmptyAssessments() = apply {
    on("families/$FAMILY_ID/questionnaire-catalog", """{"questionnaires":[],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic emergency guidance."}}""")
    on("families/$FAMILY_ID/assessments", "[]")
}

/**
 * A `MainViewModel` over [repo], for the screens that take one.
 *
 * Roughly a third of the app's screens take the view model rather than the repository, and every
 * one of the interesting ones does: Home, Measurements, Nutrition, the person detail. They were
 * unreachable to the first suite because `MainViewModel(app)` calls `DossierMDApp.repository(app)`,
 * which hard-casts the Application — and the real `DossierMDApp.onCreate` schedules WorkManager,
 * which Robolectric has not initialised (it creates content providers lazily, so `androidx.startup`
 * never runs and `WorkManager.getInstance` throws).
 *
 * So the Application is built WITHOUT its `onCreate`: a bare instance, given the Robolectric
 * application as its base context, with the repository field it would have populated set directly.
 * Nothing in `main/` changed, no shadow is registered, and the view model that comes out is the real
 * one — its `init` runs, `restore()` finds no session and settles on logged-out, and `vm.repo` is
 * the fake-API repository the screen then reads through.
 */
fun realApp(repo: DossierMDRepository): DossierMDApp {
    val app = DossierMDApp()
    ReflectionHelpers.callInstanceMethod<Void>(
        ContextWrapper::class.java,
        app,
        "attachBaseContext",
        ClassParameter.from(Context::class.java, RuntimeEnvironment.getApplication()),
    )
    DossierMDApp::class.java.getDeclaredField("repository")
        .apply { isAccessible = true }
        .set(app, repo)
    return app
}

/**
 * A real [MainViewModel] over [repo], built OFF the test thread — deliberately.
 *
 * Building off the main thread posts asynchronous restore until construction has completed,
 * so no restored session can publish into partially initialized observable delegates. Account
 * formats now hydrate atomically from confirmed Me, rather than from startup device-style keys.
 *
 * [networkValidated] answers the cold start's platform pre-check. It defaults to a validated
 * network because Robolectric's default network never is, and every suite written before the
 * pre-check expects the cold start to try the network first.
 */
fun testViewModel(repo: DossierMDRepository, networkValidated: () -> Boolean = { true }): MainViewModel {
    var vm: MainViewModel? = null
    var failure: Throwable? = null
    val thread = Thread {
        runCatching { vm = MainViewModel(realApp(repo), networkValidated) }.onFailure { failure = it }
    }
    thread.isDaemon = true
    thread.start()
    thread.join(10_000)
    check(!thread.isAlive) { "View model construction did not finish within 10000 ms" }
    failure?.let { throw it }
    return vm!!.also { SessionHarnessCleanupRule.own(it) }
}

/** Retire fixture work and durable credentials as well as person selection, even on failure.
 * DataStore is process-wide: a saved fixture otherwise becomes the next raw VM's cold start.
 * TWIN: iOS OfflineRecoveryTests.swift VMFixture.tearDown clears its saved session. */
class SessionHarnessCleanupRule : org.junit.rules.TestRule {
    private val models = androidx.lifecycle.ViewModelStore()
    private val tokenStores = linkedSetOf<TokenStore>()
    private val repositories = linkedSetOf<DossierMDRepository>()
    private val modelJobs = linkedSetOf<Job>()
    private var modelNumber = 0

    companion object {
        private val current = ThreadLocal<SessionHarnessCleanupRule>()

        internal fun own(model: MainViewModel) {
            current.get()?.let {
                it.models.put("screen-${it.modelNumber++}", model)
                it.tokenStores += model.repo.tokens
                it.repositories += model.repo
                model.viewModelScope.coroutineContext[Job]?.let(it.modelJobs::add)
            }
        }

        internal fun own(repo: DossierMDRepository) {
            current.get()?.let { it.repositories += repo; it.tokenStores += repo.tokens }
        }
    }

    fun close() {
        models.clear()
        if (modelJobs.isEmpty() && repositories.isEmpty() && tokenStores.isEmpty()) return
        runSessionIo(timeoutMs = 15_000) {
            modelJobs.forEach { it.cancelAndJoin() }
            repositories.forEach { stopSessionWorkers(it) }
            tokenStores.forEach {
                it.onSessionEnding = null
                it.onSessionEndingAborted = null
                it.beforeCredentialRead = {}
                it.beforeSessionAdoptionRead = {}
                it.clear()
                it.reminderPublication.currentRetirement?.finish()
            }
        }
        modelJobs.clear()
        repositories.clear()
        tokenStores.clear()
    }

    override fun apply(base: org.junit.runners.model.Statement, description: org.junit.runner.Description) =
        object : org.junit.runners.model.Statement() {
            override fun evaluate() {
                val previous = current.get()
                current.set(this@SessionHarnessCleanupRule)
                try { base.evaluate() } finally {
                    try {
                        close()
                    } finally {
                        ActivePerson.clear()
                        current.set(previous)
                    }
                }
            }
        }
}

/** Retire and join independent send/refresh workers before their fixture files disappear. */
internal suspend fun stopSessionWorkers(repo: DossierMDRepository) {
    val scopes = listOf(
        ReflectionHelpers.getField<CoroutineScope>(repo, "vaultScope"),
        ReflectionHelpers.getField<CoroutineScope>(repo.tokens, "refreshScope"),
    )
    scopes.forEach { it.cancel() }
    scopes.forEach { it.coroutineContext[Job]?.cancelAndJoin() }
}

/**
 * A real ViewModel whose tokenless restore settles before publishing the fixture session.
 * Clear inherited tokens/lock flags first: otherwise restore may retain a session or open the
 * lock screen and never reach LoggedOut. Seed credentials, locks and vault data AFTER this helper;
 * use [testViewModel] directly when exercising a real cold-start restore.
 */
fun ComposeContentTestRule.loggedInTestViewModel(
    repo: DossierMDRepository,
    session: Session = testSession(),
): MainViewModel {
    clearSessionStore(repo.tokens)
    val vm = testViewModel(repo)
    waitUntil(5_000) {
        ShadowLooper.idleMainLooper()
        vm.auth == AuthState.LoggedOut
    }
    runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
    publishTestSession(vm, session)
    return vm
}

/** Mirror MainViewModel's publication when a fixture supplies a session without signing in. */
fun ComposeContentTestRule.publishTestSession(vm: MainViewModel, session: Session) {
    runOnIdle {
        ReflectionHelpers.callInstanceMethod<Unit>(vm, "publishSession",
            ReflectionHelpers.ClassParameter.from(Session::class.java, session))
    }
}

/** Observe session continuations on Robolectric's paused Main looper during bounded waits. */
fun ComposeContentTestRule.waitForSessionCondition(
    timeoutMs: Long = 5_000,
    condition: () -> Boolean,
) = waitUntil(timeoutMs) { ShadowLooper.idleMainLooper(); condition() }

/**
 * Wait for fixture IO without blocking the main looper, which session-ending callbacks need.
 * The session-store teardown (`mm_session`) is one such caller.
 *
 * TokenStore moves edit transforms to IO, but an offline session still publishes its preferences
 * on Main. A runBlocking test on Robolectric's main thread prevents that publication forever.
 * Use an independent IO scope while pumping Main; fail within the real-time bound and cancel the
 * worker on failure. The completed await propagates failures without holding Main during IO.
 * Non-timeout failures retain their type and message; coroutine stack-trace recovery may return
 * a copy with the original as its cause, so callers must not require instance identity.
 */
fun <T> ComposeContentTestRule.runSessionIo(
    timeoutMs: Long = 10_000,
    block: suspend CoroutineScope.() -> T,
): T = runSessionIo(timeoutMs, { completed -> waitForSessionCondition(timeoutMs, completed) }, block)

/** The same IO/Main handshake for Robolectric tests without a Compose rule. Call from Main. */
fun <T> runSessionIo(
    timeoutMs: Long = 10_000,
    block: suspend CoroutineScope.() -> T,
): T = runSessionIo(timeoutMs, { completed ->
    val deadline = System.nanoTime() + java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(timeoutMs)
    while (true) {
        ShadowLooper.idleMainLooper()
        if (completed()) break
        assertTrue("The IO operation did not finish within $timeoutMs ms", System.nanoTime() < deadline)
        Thread.sleep(10)
    }
}, block)

private fun <T> runSessionIo(
    timeoutMs: Long,
    waitForCompletion: (() -> Boolean) -> Unit,
    block: suspend CoroutineScope.() -> T,
): T {
    val scope = CoroutineScope(Dispatchers.IO)
    val operation = scope.async { withTimeout(timeoutMs, block) }
    try {
        waitForCompletion { operation.isCompleted }
        // Already completed: rethrow the operation's own failure while keeping the join bounded.
        return runBlockingWithTimeout { operation.awaitWithTimeout() }
    } catch (stalled: ComposeTimeoutException) {
        throw AssertionError("The IO operation did not finish within $timeoutMs ms", stalled)
    } catch (stalled: TimeoutCancellationException) {
        throw AssertionError("The IO operation did not finish within $timeoutMs ms", stalled)
    } finally {
        scope.cancel()
    }
}

fun ComposeContentTestRule.clearSessionStore(tokens: TokenStore, timeoutMs: Long = 10_000) {
    runSessionIo(timeoutMs) { tokens.clear() }
    ActivePerson.clear()
}

/** The signed-in user, with the welcome wizard already dismissed so Home shows the dashboard the
 *  returning user sees rather than first-run setup. */
fun testSession(
    role: String = "owner",
    displayName: String = "Robert Ellison",
    selfMemberId: String? = "mem-1",
    onboarding: Map<String, String> = mapOf("welcome" to "done"),
    // A setup under test is past its required first choice unless the test says otherwise.
    unitSystem: String? = if ("welcome" in onboarding) null else "metric",
    usage: UsageOut? = null,
    format: AccountFormatPreferences = AccountFormatPreferences(),
    featureFlags: Map<String, Boolean> = TEST_FEATURE_FLAGS,
    flagResolution: com.dossiermd.data.FlagResolution = com.dossiermd.data.FlagResolution.RESOLVED,
) = Session(
    me = Me(
        id = "user-1",
        email = "robert@example.com",
        display_name = displayName,
        country = format.country,
        timezone = format.timezone,
        date_style = format.date_style,
        time_style = format.time_style,
        onboarding = onboarding,
        unit_system = unitSystem,
        units = listOf(UnitDto(FAMILY_ID, "Ellison household", is_personal = true, role = role)),
    ),
    activeFamilyId = FAMILY_ID,
    selfMemberId = selfMemberId,
    role = role,
    usage = usage,
    featureFlags = featureFlags,
    flagResolution = flagResolution,
)

/**
 * Compose [content] in the drawings' frame.
 *
 * [below] and [trailing] fill the two header slots the shell owns rather than the screen: a hub's
 * sub-tab row and the person-switcher chip. They are passed the way `AppRoot` passes them — through
 * the composition locals `ScreenColumn` reads — so a Track screen captured here carries the same
 * header it carries in the app.
 */
fun ComposeContentTestRule.renderScreen(
    theme: ThemeMode = ThemeMode.LIGHT,
    widthDp: Int = PHONE_WIDTH_DP,
    heightDp: Int = PHONE_HEIGHT_DP,
    fontScale: Float = 1f,
    highContrast: Boolean = false,
    below: (@Composable ColumnScope.() -> Unit)? = null,
    trailing: (@Composable () -> Unit)? = null,
    content: @Composable () -> Unit,
) {
    // Resize the EMULATED DEVICE, not just the composition's Configuration.
    //
    // Providing `LocalConfiguration` alone tells the layout it has 412dp; it does not give the
    // host window the pixels. Robolectric's default display is 320x470dp, so the window clips
    // everything past it — a 412dp-wide capture came back 320px wide with its right-hand card
    // sliced off, and a row composed below 470dp could not even be clicked, because a tap is
    // delivered at coordinates the window does not contain. Setting the qualifiers first makes
    // the device the size the capture claims.
    RuntimeEnvironment.setQualifiers("+w${widthDp}dp-h${heightDp}dp")
    // Dialogs compose in a separate Android window, whose density comes from Resources.
    // The composition-local override below alone only enlarges the main screen. Set the
    // real resource font scale too, resetting explicitly for every render (including 1x).
    RuntimeEnvironment.setFontScale(fontScale)
    setContent {
        val base = LocalConfiguration.current
        val config = Configuration(base).apply {
            screenWidthDp = widthDp
            screenHeightDp = heightDp
        }
        val density = LocalDensity.current
        CompositionLocalProvider(
            LocalConfiguration provides config,
            LocalDensity provides Density(density.density, fontScale),
            LocalScreenBelow provides below,
            LocalScreenTrailing provides trailing,
        ) {
            DossierMDTheme(mode = theme, highContrast = highContrast) {
                Box(
                    Modifier
                        .size(widthDp.dp, heightDp.dp)
                        .background(MaterialTheme.colorScheme.background),
                ) { content() }
            }
        }
    }
}

/** How many nodes carry [text]. */
fun ComposeContentTestRule.countOf(text: String) =
    onAllNodesWithText(text, substring = true).fetchSemanticsNodes().size

/**
 * Wait for the screen's `load(...)` blocks to land.
 *
 * `waitForIdle` is not enough: a response is delivered on OkHttp's dispatcher thread and resumed
 * onto the composition's main dispatcher, so the test thread can reach an idle composition strictly
 * before the body arrives. Waiting on a string only the DATA can produce is the honest signal.
 */
fun ComposeContentTestRule.awaitText(text: String) {
    try {
        // Pump like [waitUntilShowing]: a state write made outside composition (a view model's, a
        // response resuming a coroutine) is otherwise sometimes not applied until the wait runs out
        // (see there). Every red on this wait that passed alone was a screen that had the data but
        // had not recomposed.
        waitUntilAnswered(timeoutMillis = 20_000) {
            ShadowLooper.idleMainLooper()
            androidx.compose.runtime.snapshots.Snapshot.sendApplyNotifications()
            transientLayoutAs(false) { countOf(text) > 0 }
        }
    } catch (timeout: ComposeTimeoutException) {
        // Say what the screen showed instead: a bare "condition not satisfied" cannot tell a stale
        // string from a screen that never got there.
        val waiting = PendingAdd.target?.let { " || Quick add not taken: $it" }.orEmpty()
        throw ComposeTimeoutException("Never saw \"$text\". On screen: ${visibleTexts()} || Requests: ${FakeApi.recentRequests()}$waiting")
    }
}

/** [waitUntil] whose timeout says what the screen showed instead of a bare "condition not satisfied".
 *
 *  Each poll also delivers pending snapshot-apply notifications by hand. A state write made outside
 *  composition (a view model publishing a session, a response resuming a coroutine) normally reaches
 *  the recomposer through a message posted to the main looper. Observed: after certain earlier tests in
 *  the same JVM that write was not applied until the wait had already run out (the Genetics "Loading
 *  people" and the held Compare-with-an-earlier-record reds, class-order dependent; a two-test repro is
 *  `ownedInboxDetailAndPartRetryWaitForCoreResolution` then the Genetics test). Forcing the
 *  notification on every poll makes both reds go away; the exact lost-message cause is not pinned down. */
fun ComposeContentTestRule.waitUntilShowing(timeoutMillis: Long = 1_000, condition: () -> Boolean) {
    try {
        waitUntilAnswered(timeoutMillis) {
            ShadowLooper.idleMainLooper()
            androidx.compose.runtime.snapshots.Snapshot.sendApplyNotifications()
            transientLayoutAs(false, condition)
        }
    } catch (timeout: ComposeTimeoutException) {
        throw ComposeTimeoutException("Condition not satisfied after $timeoutMillis ms. On screen: ${visibleTexts()} || Requests: ${FakeApi.recentRequests()}")
    }
}

/** The texts, edit values and content descriptions on screen (merged tree, first 80), for failure messages.
 *  A description is shown as "[description]". */
fun ComposeContentTestRule.visibleTexts(): String = runCatching {
    val props = androidx.compose.ui.semantics.SemanticsProperties
    onAllNodes(androidx.compose.ui.test.SemanticsMatcher("has text") {
        it.config.contains(props.Text) || it.config.contains(props.EditableText) || it.config.contains(props.ContentDescription)
    }).fetchSemanticsNodes().take(80).joinToString(" | ") { node ->
        val text = node.config.getOrNull(props.Text)?.joinToString("/") { it.text }
            ?: node.config.getOrNull(props.EditableText)?.text
        val description = node.config.getOrNull(props.ContentDescription)?.joinToString("/")
        (listOfNotNull(text, description?.let { "[$it]" }).joinToString(" ")).replace('\n', ' ').take(120)
    }
}.getOrElse { "(unavailable: ${it.message})" }

/** For manually clocked UI with a focused field or ongoing animation. Pump one frame per check
 *  so network replies, recomposition and focus return can land without waiting for animation idle. */
fun ComposeContentTestRule.awaitUiWithFrames(condition: () -> Boolean) {
    waitUntil(timeoutMillis = 20_000) {
        org.robolectric.shadows.ShadowLooper.idleMainLooper()
        androidx.compose.runtime.snapshots.Snapshot.sendApplyNotifications()
        mainClock.advanceTimeByFrame()
        condition()
    }
}

/** ScrollBy animates on the manual clock too. Finish that real scroll before performScrollTo's
 *  synchronous retry loop, which cannot supply animation frames when autoAdvance is false. */
fun SemanticsNodeInteraction.scrollIntoViewWithFrames(compose: ComposeContentTestRule): SemanticsNodeInteraction {
    val parent = generateSequence(fetchSemanticsNode().parent) { it.parent }
        .first { it.config.getOrNull(SemanticsActions.ScrollBy)?.action != null }
    val viewport = parent.boundsInRoot
    val bounds = getUnclippedBoundsInRoot()
    val delta = with(compose.density) {
        when {
            bounds.top.toPx() < viewport.top -> bounds.top.toPx() - viewport.top - 1f
            bounds.bottom.toPx() > viewport.bottom -> bounds.bottom.toPx() - viewport.bottom + 1f
            else -> 0f
        }
    }
    if (delta != 0f) {
        compose.runOnUiThread { parent.config[SemanticsActions.ScrollBy].action!!(0f, delta) }
    }
    // Being inside the viewport does not mean the animated scroll has stopped. A tap
    // during its last frames can miss a button in a tall recent-auth/code-entry form.
    var previous = bounds
    var stableFrames = 0
    compose.awaitUiWithFrames {
        val current = getUnclippedBoundsInRoot()
        stableFrames = if (current == previous) stableFrames + 1 else 0
        previous = current
        with(compose.density) {
            stableFrames >= 3 && current.top.toPx() >= viewport.top && current.bottom.toPx() <= viewport.bottom &&
                current.left.toPx() >= viewport.left && current.right.toPx() <= viewport.right
        }
    }
    return this
}

/**
 * Settle every in-flight `load(...)` spinner before a capture.
 *
 * [awaitText] proves the data a test interacts with has landed; it says nothing about a card
 * ELSEWHERE on the screen that is still loading and therefore still drawing its skeleton.
 * Capturing then gives a golden that flips between a skeleton and the settled card with no change
 * to the screen behind it — the one signal `android/CLAUDE.md` tells reviewers to trust, spent on
 * noise. Wait for the skeletons and the indeterminate indicators to clear before a whole-screen capture.
 */
fun ComposeContentTestRule.awaitNoLoader() {
    waitUntil(timeoutMillis = 20_000) {
        onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .fetchSemanticsNodes()
            .isEmpty() &&
            onAllNodes(hasTestTag(READ_LOADING_TAG)).fetchSemanticsNodes().isEmpty()
    }
}

/**
 * Settle the metric screen's reads below its chart — the reading-level statistics and, for heart
 * rate, the activity read — before a capture. The chart landing says nothing about them (they are
 * separate requests), and they are text lines rather than spinners, so [awaitNoLoader] cannot see
 * them: a capture in between drew "Loading reading-level statistics…" on one run and the analytics
 * card on the next.
 */
fun ComposeContentTestRule.awaitMeasurementDetail() {
    // The band and status come from the summary's delivered policy, a read of its own: until it
    // lands the card reads "No reference range", which a capture must not bake in as the screen's state.
    waitUntil(timeoutMillis = 20_000) {
        countOf("Loading reading-level statistics") == 0 && countOf("Loading activity") == 0 &&
            countOf("No reference range") == 0
    }
}

/** A capture is a no-op under a plain `testDebugUnitTest`, so every test also asserts on the tree —
 *  otherwise a blank golden would pass forever. */
fun ComposeContentTestRule.shows(text: String) {
    assertTrue("expected \"$text\" in the tree", countOf(text) > 0)
}

fun ComposeContentTestRule.capture(name: String) {
    settleFakeApi()
    onRoot().captureRoboImage("src/test/snapshots/$name.png", SCREENSHOT_OPTIONS)
}

fun ComposeContentTestRule.captureExact(name: String) {
    settleFakeApi()
    onRoot().captureRoboImage("src/test/snapshots/$name.png", EXACT_SCREENSHOT_OPTIONS)
}

/** Select the dialog's separate root. [nodeOnly] bypasses Roborazzi's multi-window fallback,
 *  excluding the covered page; the default preserves existing full-window golden framing. */
fun ComposeContentTestRule.captureDialog(name: String, nodeOnly: Boolean = false) {
    settleFakeApi()
    val node = onNode(isDialog())
    if (nodeOnly) {
        // Roborazzi's multi-window fallback includes the page behind a dialog. Capture Compose's
        // node bitmap first when only the form is under test, as captureTagged does below.
        node.captureToImage().asAndroidBitmap()
            .captureRoboImage("src/test/snapshots/$name.png", SCREENSHOT_OPTIONS)
    } else {
        node.captureRoboImage("src/test/snapshots/$name.png", SCREENSHOT_OPTIONS)
    }
}

/** Capture a specifically tagged surface without unrelated asynchronous content behind it. */
fun ComposeContentTestRule.captureTagged(tag: String, name: String) {
    settleFakeApi()
    val node = onNodeWithTag(tag)
    node.captureToImage().asAndroidBitmap()
        .captureRoboImage("src/test/snapshots/$name.png", SCREENSHOT_OPTIONS)
}

// TWIN: iOS RecoveryResponseGate (OfflineRecoveryTests.swift). Hold a response until the test
// has asserted that the other operation completed while this request was still pending.
class ControlledResponse(private val holdSeconds: Long = 10) {
    private val entered = java.util.concurrent.CountDownLatch(1)
    private val released = java.util.concurrent.CountDownLatch(1)
    val isPending: Boolean get() = entered.count == 0L && released.count != 0L
    fun release() { released.countDown() }
    fun respond(body: String, status: Int = 200): okhttp3.mockwebserver.MockResponse {
        entered.countDown()
        check(released.await(holdSeconds, java.util.concurrent.TimeUnit.SECONDS)) { "Response gate was not released" }
        return okhttp3.mockwebserver.MockResponse().setResponseCode(status)
            .setHeader("Content-Type", "application/json").setBody(body)
    }
}

/** No documents linked to any record in [records] (JSON arrays), for the record pages that ask. */
internal fun FakeApi.withEmptyDocumentLinks(familyId: String, vararg records: String): FakeApi = apply {
    records.flatMap { com.google.gson.JsonParser.parseString(it).asJsonArray }.forEach {
        on("families/$familyId/records/${it.asJsonObject["id"].asString}/document-links", """{"documents":[],"collections":[]}""")
    }
}
