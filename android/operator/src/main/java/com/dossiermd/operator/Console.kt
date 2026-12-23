package com.dossiermd.operator

import android.os.Build
import com.dossiermd.BuildConfig
import com.dossiermd.data.AppGson
import com.google.gson.JsonParseException
import com.google.gson.JsonParser
import java.io.IOException
import java.security.SecureRandom
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.delay
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** 32 random bytes as text: operation IDs and the phone's credential ID. */
fun randomId(): String = PhoneCredential.base64Url(ByteArray(32).also(SecureRandom()::nextBytes))

private const val TRANSPORT = "X-Session-Transport"

/**
 * One console, from the first request of a sign-in to its sign-out. It speaks the web console's own
 * session protocol (`shared/src/browserSession.ts`): cookies and tokens live in this object only and
 * are gone with it, so every new unlock is a new sign-in. [onEnded] runs when the server ends the session.
 */
class Console(val origin: String, private val onEnded: () -> Unit = {}) {
    private class Context(val id: String, val epoch: Long)

    private val cookies = MemoryCookies()
    @Volatile private var context: Context? = null
    @Volatile private var access: String? = null
    private val refreshing = Any()
    /** Kept until the server answers, so a repeated refresh is the same one. */
    private var refreshId: String? = null

    private val client = OkHttpClient.Builder()
        .callTimeout(60, TimeUnit.SECONDS)
        // A redirect could carry a password to another address.
        .followRedirects(false)
        .cookieJar(cookies)
        .addInterceptor { chain ->
            // The server gives the assistant's model 30 seconds, and says so itself when that is not enough.
            val slow = chain.request().url.encodedPath.endsWith("/admin/ai-settings/test")
            (if (slow) chain.withReadTimeout(45, TimeUnit.SECONDS) else chain).let { it.proceed(it.request()) }
        }
        .addInterceptor(::intercept)
        .build()

    /** Sends a request once. Challenges and codes work once, so a silent repeat after a lost answer
     *  would turn "it may have worked" into "refused". */
    private val once = client.newBuilder().retryOnConnectionFailure(false).build()

    private val retrofit = Retrofit.Builder()
        .baseUrl("$origin/api/")
        .callFactory { request -> (if (request.method == "GET") client else once).newCall(request) }
        .addConverterFactory(GsonConverterFactory.create(AppGson))
        .build()

    val api = service(ConsoleApi::class.java)

    /** Another part of the console's API, asked in the same session. */
    fun <T> service(type: Class<T>): T = retrofit.create(type)

    /** Opens the context that a sign-in or a pairing runs in. */
    suspend fun begin() {
        val read = api.context(BrowserContextRead())
        context = Context(read.context_id, read.epoch)
        val reserved = api.context(BrowserContextBegin(read.epoch, randomId()))
        context = Context(reserved.context_id, reserved.epoch)
    }

    suspend fun signIn(answer: AdminFactorAnswerRequest) {
        access = api.signinComplete(answer).access_token
    }

    /** Forgets the session at once, then tells the server. Without a connection it keeps trying for
     *  some minutes; after that the server's idle limit ends the session. */
    suspend fun end() {
        val ended = context ?: return
        access = null
        context = null
        val request = BrowserLogoutRequest(ended.id, ended.epoch, randomId())
        var wait = 1_000L
        while (wait <= 256_000L) {
            try {
                api.logout(request)
                break
            } catch (e: Exception) {
                val later = e is IOException || (e is HttpException && (e.code() == 429 || e.code() >= 500))
                if (!later) break
                delay(wait)
                wait *= 2
            }
        }
        cookies.clear()
    }

    private fun intercept(chain: Interceptor.Chain): Response {
        val used = access
        val response = chain.proceed(prepared(chain.request(), used))
        if (response.code != 401 || used == null) return response
        // One answer may be open at a time, so the refusal is copied before the renewal.
        val refusal = response.newBuilder().body(response.peekBody(64 * 1024)).build()
        response.close()
        // Access lasts minutes. One request renews it; the others wait here for its result.
        val renewed = synchronized(refreshing) {
            if (access == used) refresh(chain)
            access
        } ?: return refusal
        return chain.proceed(prepared(chain.request(), renewed))
    }

    private fun prepared(request: Request, access: String?): Request = request.newBuilder().apply {
        header("User-Agent", "DossierMD-Operator/${BuildConfig.VERSION_NAME} (Android ${Build.VERSION.RELEASE})")
        access?.let { header("Authorization", "Bearer $it") }
        if (request.header(TRANSPORT) != null) {
            header("Origin", origin)
            header("X-DossierMD-CSRF", "1")
            val epoch = (request.tag(retrofit2.Invocation::class.java)?.arguments()?.firstOrNull() as? BrowserLogoutRequest)
                ?.target_epoch ?: context?.epoch
            epoch?.let { header("X-Auth-Context-Epoch", it.toString()) }
        }
    }.build()

    /** Sets a new [access], or ends the session when the server refuses. */
    private fun refresh(chain: Interceptor.Chain) {
        val id = refreshId ?: randomId().also { refreshId = it }
        val request = Request.Builder()
            .url("$origin/api/admin/auth/refresh")
            .header(TRANSPORT, "browser")
            .post(AppGson.toJson(BrowserRefreshRequest(id)).toRequestBody("application/json".toMediaType()))
            .build()
        chain.proceed(prepared(request, access = null)).use { answer ->
            when {
                answer.isSuccessful -> {
                    // Only an IOException may leave an interceptor: OkHttp ends the app on any other.
                    val session: BrowserSessionOut? = try {
                        AppGson.fromJson(answer.body.string(), BrowserSessionOut::class.java)
                    } catch (e: JsonParseException) {
                        throw IOException("The renewal wasn't answered by the console", e)
                    }
                    access = session?.access_token ?: throw IOException("The renewal had no answer")
                    refreshId = null
                }
                answer.code in setOf(400, 401, 403, 409) -> {
                    access = null
                    onEnded()
                }
                else -> throw IOException("The session could not be renewed")
            }
        }
    }
}

/** Cookies for one [Console], never written to disk. OkHttp decides which request each one fits. */
private class MemoryCookies : CookieJar {
    private val held = mutableMapOf<String, Cookie>()

    @Synchronized
    override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) = cookies.forEach { held[it.name] = it }

    @Synchronized
    override fun loadForRequest(url: HttpUrl): List<Cookie> =
        held.values.filter { it.expiresAt > System.currentTimeMillis() && it.matches(url) }

    @Synchronized
    fun clear() = held.clear()
}

/** The refusal code in the console's own answer, if [error] carries one. */
fun refusalCode(error: Throwable): String? = refusal(error)?.first

/** What to tell the operator about [error]. Only the console's own sentences are shown as they are. */
fun errorMessage(error: Throwable, fallback: String = "Something went wrong. Try again."): String = when (error) {
    is PhoneException -> error.message!!
    is HttpException -> refusal(error).let { it?.second ?: EXTENSION.refusals[it?.first] ?: REFUSAL_COPY[it?.first] } ?: "$fallback (${error.code()})"
    is IOException -> "Can't reach the console. Check your connection and try again."
    else -> fallback
}

/** The answer's `detail` as code and sentence. TWIN: `parseError` in admin/src/lib/api.ts. */
private fun refusal(error: Throwable): Pair<String?, String?>? {
    // A copy of the body, so a second look at the same error reads it again.
    val body = (error as? HttpException)?.response()?.errorBody()?.source()?.peek()?.readUtf8() ?: return null
    return runCatching {
        val detail = JsonParser.parseString(body).asJsonObject["detail"]
        when {
            detail.isJsonPrimitive -> detail.asString.let { text -> text.takeIf { ' ' !in it } to text.takeIf { ' ' in it } }
            detail.isJsonArray -> null to detail.asJsonArray[0].asJsonObject["msg"].asString
            else -> detail.asJsonObject["code"]?.asString to detail.asJsonObject["message"]?.asString
        }
    }.getOrNull()
}
