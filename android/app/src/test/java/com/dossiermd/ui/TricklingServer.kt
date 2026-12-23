package com.dossiermd.ui

import android.content.Context
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenStore
import com.dossiermd.health.HealthConnectManager
import okhttp3.Call
import okhttp3.EventListener
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okio.Buffer
import org.robolectric.RuntimeEnvironment
import org.robolectric.shadows.ShadowLooper
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * A DossierMD server that answers but never finishes answering: the headers arrive at once and
 * the body then trickles in a few bytes at a time, for as long as the test runs.
 *
 * This is the "slow" network — a proxy or a one-bar link that is
 * still delivering, just barely. It is the one shape the socket timeouts can never end: OkHttp's
 * read timeout is a per-read INACTIVITY timer, and every chunk resets it. A stalled connect or a
 * silent server at least trips that timer after 10 s; this never does, so only a coroutine deadline
 * at the call site stops it. The body is whitespace, so a JSON read keeps consuming it too.
 *
 * [answer] switches one path to a healthy, complete response — the network recovering before the
 * user taps Retry. [finished] says whether the client has let go of a path's call — one sign,
 * independent of the UI, that a read is no longer in flight. The default body (1 MiB at
 * ~160 B/s) outlasts any test by hours; pass a small [bodyBytes] where a test must also END on
 * unfixed code rather than hang the JVM.
 */
class TricklingServer(private val bodyBytes: Int = 1 shl 20) {
    private val server = MockWebServer()
    private val healthy = ConcurrentHashMap<String, Pair<ByteArray, AtomicInteger>>()

    /** Request paths (no query), in arrival order. */
    val requests = ConcurrentLinkedQueue<String>()

    /** Paths whose call the client has ended — body read to the end, closed early, or failed. */
    private val ended = ConcurrentLinkedQueue<String>()
    private val listener = object : EventListener() {
        override fun callEnd(call: Call) { ended.add(call.path()) }
        override fun callFailed(call: Call, ioe: IOException) { ended.add(call.path()) }
    }
    private fun Call.path() = request().url.encodedPath.trimStart('/')

    init {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty().substringBefore('?').trimStart('/')
                requests.add(path)
                healthy[path]?.takeIf { (_, left) -> left.getAndDecrement() > 0 }?.let { (bytes, _) ->
                    return MockResponse()
                        .setHeader("Content-Type", "application/octet-stream")
                        .setBody(Buffer().write(bytes))
                }
                return MockResponse()
                    .setHeader("Content-Type", "application/json")
                    .setBody(Buffer().write(ByteArray(bodyBytes) { ' '.code.toByte() }))
                    // ~160 B/s: every chunk lands well inside the 10 s read timeout.
                    .throttleBody(16, 100, TimeUnit.MILLISECONDS)
            }
        }
    }

    /** Answer the next [times] requests for [path] promptly and completely with [body] (by
     *  default every one from now on); after that it trickles again. */
    fun answer(path: String, body: ByteArray, times: Int = Int.MAX_VALUE) {
        healthy[path] = body.copyOf() to AtomicInteger(times)
    }

    /** How many times [path] has been requested. */
    fun requested(path: String) = requests.count { it == path }

    /** How many of [path]'s calls the client has ended. A read still trickling in has not. */
    fun finished(path: String) = ended.count { it == path }

    fun service(): ApiService = Retrofit.Builder()
        .baseUrl(server.url("/"))
        .client(OkHttpClient.Builder().eventListener(listener).build())
        .addConverterFactory(GsonConverterFactory.create(AppGson))
        .build()
        .create(ApiService::class.java)

    /** A real repository over this server, vault-less so `repo.api` is a plain pass-through. */
    fun repository(): DossierMDRepository {
        val ctx: Context = RuntimeEnvironment.getApplication()
        return DossierMDRepository(service(), TokenStore(ctx), HealthConnectManager(ctx))
    }

    fun stop() = server.shutdown()
}

/**
 * Wait until [server] has seen [path] — through the compose rule, because a read that starts
 * behind a debounce `delay` or a click only runs as the composition's clock moves.
 */
fun ComposeContentTestRule.awaitRequest(server: TricklingServer, path: String) =
    waitUntil(10_000) { server.requested(path) >= 1 }

/**
 * Advance the composition's virtual clock by [totalMs], one second at a time.
 *
 * `LaunchedEffect`'s `withTimeout` runs on the compose test scheduler, which moves only when the
 * main clock does; the Robolectric looper is pumped alongside it, as `LoadRetryTest` does, for
 * anything the screen posts there. The trickling body is REAL time on `Dispatchers.IO`, so this
 * jumps the deadline forward without the network having gone anywhere.
 */
fun ComposeContentTestRule.advanceVirtualTime(totalMs: Long, stepMs: Long = 1_000) {
    var advanced = 0L
    while (advanced < totalMs) {
        mainClock.advanceTimeBy(stepMs, ignoreFrameDuration = true)
        ShadowLooper.idleMainLooper(stepMs, TimeUnit.MILLISECONDS)
        advanced += stepMs
    }
}
