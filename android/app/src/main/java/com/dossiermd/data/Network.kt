package com.dossiermd.data

import kotlinx.coroutines.runBlocking
import com.dossiermd.BuildConfig
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.AuthRetry
import com.dossiermd.ui.parseAuthRetry
import java.io.IOException
import java.io.InterruptedIOException
import okhttp3.Authenticator
import okhttp3.Dispatcher
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.Route
import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** Admission is an offline retry, never a session rejection or a cause containing one. */
class RefreshDeferredIOException(val retry: AuthRetry) : IOException("DossierMD is offline")

/** Inspect a buffered copy; rejection/refusal readers retain the original Retrofit body. */
internal fun peekErrorDetail(error: retrofit2.HttpException): com.google.gson.JsonElement? = runCatching {
    val body = error.response()?.errorBody() ?: return@runCatching null
    synchronized(body) {
        val source = body.source()
        source.request(65_536)
        val copy = source.buffer.clone()
        val raw = copy.readUtf8(minOf(copy.size, 65_536))
        com.google.gson.JsonParser.parseString(raw).takeIf { it.isJsonObject }?.asJsonObject?.get("detail")
    }
}.getOrNull()

// Exact refusal codes. Twins: web src/lib/reportAvailability.ts ↔ iOS UI/Roles.swift.
const val RESTORE_REPLAY_CODE = "restore_replay_pending"
const val RESTORE_GATE_BUSY_CODE = "restore_gate_busy"

/** The structured `detail.code`, or a bare string detail token, read from a buffered copy. */
fun errorDetailCode(error: retrofit2.HttpException): String? {
    val detail = peekErrorDetail(error) ?: return null
    return when {
        detail.isJsonObject -> detail.asJsonObject.get("code")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
        detail.isJsonPrimitive && detail.asJsonPrimitive.isString -> detail.asString
        else -> null
    }
}

/** Exactly the recovery or busy 503 — matched before any generic 5xx/unreachable
 *  handling so neither is mistaken for Offline or for an ordinary conflict. */
fun isRestoreRefusal(error: retrofit2.HttpException): Boolean {
    val code = errorDetailCode(error)
    return error.code() == 503 && (code == RESTORE_REPLAY_CODE || code == RESTORE_GATE_BUSY_CODE)
}

/** An exact JSON foreground-admission 503 (kdf/zip/parser busy, parser unavailable,
 *  security store; plus the key service's `kms_busy`). Kept typed so a dialog shows its
 *  deadline, never Offline. Twin: iOS `isForegroundRefusal` in UI/Roles.swift. */
fun isForegroundRefusal(error: retrofit2.HttpException): Boolean =
    error.code() == 503 && errorDetailCode(error) in setOf(
        "kdf_busy", "zip_busy", "parser_busy", "parser_unavailable", "security_store_unavailable",
        "kms_busy",
    )

/** The same exact JSON 503 refusal, read from a raw response body (the offline replay drain).
 *  Install-wide, never a verdict on one queued entry. Twin: iOS `ReplayWorker.swift`. */
fun isRestoreRefusalBody(status: Int, body: String?): Boolean {
    if (status != 503 || body == null) return false
    val code = runCatching {
        val detail = com.google.gson.JsonParser.parseString(body).asJsonObject.get("detail")
        detail?.takeIf { it.isJsonObject }?.asJsonObject?.get("code")?.asString
    }.getOrNull()
    return code == RESTORE_REPLAY_CODE || code == RESTORE_GATE_BUSY_CODE
}

fun authRetry(error: Throwable, nowEpochSeconds: Double): AuthRetry? {
    var current: Throwable? = error
    repeat(8) {
        val cause = current ?: return null
        if (cause is RefreshDeferredIOException) return cause.retry
        if (cause is retrofit2.HttpException) {
            if (cause.code() != 429 && cause.code() != 503) return null
            val detail = peekErrorDetail(cause)?.takeIf { it.isJsonObject }?.asJsonObject
            if (cause.code() == 503 && detail?.get("code")?.takeIf { it.isJsonPrimitive }?.asString == "security_store_unavailable") {
                return AuthRetry(5, nowEpochSeconds + 5, false, securityStoreUnavailable = true)
            }
            if (cause.code() == 429) {
                val headers = cause.response()?.headers()
                val header = headers?.get("Retry-After")
                val bodyDuration = detail?.get("retry_after_seconds")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }
                    ?.asDouble?.takeIf { it.isFinite() && it > 0 && it <= 9_007_199_254_740_991.0 && it == kotlin.math.floor(it) }
                    ?.toLong()?.toString()
                return parseAuthRetry(header ?: bodyDuration, headers?.get("Date"), nowEpochSeconds)
            }
        }
        current = cause.cause
    }
    return null
}

/** Thrown by [ClientSignalInterceptor] in place of DossierMD's 426 `client_upgrade_required`.
 *  It carries the offline sentinel on purpose: every caller then treats the request as "could not
 *  ask" ([OfflinePolicy.isUnreachable]). A read falls back to the vault, a quick-log is queued, a
 *  replay drain stops with every entry live, a refresh is unreachable (tokens kept) and a worker
 *  retries later. Never a session rejection, and no HttpException for a 4xx rule to park. */
class ClientUpgradeRequiredException : IOException("DossierMD is offline")

/**
 * The client signal (ADR-0062) on EVERY request to DossierMD: `X-Client: android`,
 * `X-Client-Version` and `X-Client-Capabilities` ([clientSignalHeaders]; build constants only),
 * and the ONE place DossierMD's JSON 426 `client_upgrade_required` is detected. It sets
 * [ClientUpgradeState] (memory only) and fails the call as [ClientUpgradeRequiredException]. It
 * touches no token, vault, queue or generation. On the main, refresh and event-stream clients;
 * never on a third party's (LibreLinkUp). Twins: web `clientHeaders()` in web/src/lib/api.ts ↔
 * iOS Data/ApiService.swift.
 */
internal class ClientSignalInterceptor(version: String = BuildConfig.VERSION_NAME) : Interceptor {
    private val headers = clientSignalHeaders(version)

    override fun intercept(chain: Interceptor.Chain): Response {
        // Viewing the offline copy behind "Update required": nothing leaves this device except
        // the public policy re-check. Refused here, before the bearer is attached, as the same
        // "could not ask" a 426 is, so reads come from the vault and a capture stays queued.
        if (ClientUpgradeState.viewingOffline && !chain.request().url.encodedPath.endsWith(CLIENT_POLICY_PATH)) {
            throw ClientUpgradeRequiredException()
        }
        val builder = chain.request().newBuilder()
        headers.forEach { (name, value) -> builder.header(name, value) }
        val response = chain.proceed(builder.build())
        if (response.code != UPGRADE_STATUS ||
            response.header("Content-Type")?.contains("json", ignoreCase = true) != true) return response
        val body = runCatching { response.peekBody(16_384).string() }.getOrNull()
        if (!isClientUpgradeRequired(response.code, body)) return response
        response.close()
        ClientUpgradeState.raise()
        throw ClientUpgradeRequiredException()
    }
}

/** Stamps install identity on every request: `X-Device-Id` (the
 *  per-install random id from [TokenStore.deviceIdBlocking]) and `X-Device-Name` (the model,
 *  e.g. "Pixel 8"). The backend reads the device headers only where a session is minted from
 *  CREDENTIALS — login/2FA/passkey (`_finalize_signin`) and the three register paths —
 *  to recognise this install for the signed-in devices
 *  list; a sign-in from an unknown device triggers the "new sign-in" email + security
 *  notification. Reset-password and recover-account return 204 without a session or device.
 *  **`/auth/refresh` is NOT one of them** (this kdoc used to say it was): it
 *  resolves the device from the `did` claim inside the refresh token itself and only stamps
 *  last-seen, so it can neither recognise nor alert on a header. We send them there anyway
 *  because the web twin does — one request shape across clients. Web twin: `clientHeaders()`
 *  in web/src/lib/api.ts. */
private class ClientIdInterceptor(private val tokens: TokenStore) : Interceptor {
    // HTTP header values must be ASCII: keep printable chars only, cap the length, and fall
    // back to a generic label for a (rare) fully non-ASCII model name.
    private val deviceName: String =
        (android.os.Build.MODEL ?: "").filter { it.code in 0x20..0x7e }.trim().take(64)
            .ifBlank { "Android device" }

    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request().newBuilder()
            .header("X-Device-Id", tokens.deviceIdBlocking())
            .header("X-Device-Name", deviceName)
            .build()
        return chain.proceed(request)
    }
}

// TWIN: iOS Data/ApiService.swift execute; recovery acknowledgements also require explicit retry.
private fun isBulkProofOrPreparation(request: Request): Boolean {
    if (request.method != "POST") return false
    val path = request.url.encodedPath
    return path.endsWith("/auth/step-up") || path.endsWith("/auth/step-up/passkey/begin") ||
        path.endsWith("/auth/2fa/recovery/acknowledge") ||
        // A second copy finds the proof spent, and that refusal would drop the only new recovery
        // phrase while the first copy still changes the keys.
        Regex("/families/[^/]+/key-change$").containsMatchIn(path) || isExportOrder(request)
}

/** An order for a background export. It never replays after a lost answer, but a 428 that asks for
 *  keys was sent before anything was made, so the auth interceptor may send it again with them. */
private fun isExportOrder(request: Request): Boolean =
    request.method == "POST" && Regex("/families/[^/]+/exports$").containsMatchIn(request.url.encodedPath)

/** Proofs, preparations, key changes and recovery acknowledgements must not replay after a lost answer. */
internal class StepUpNoReplayInterceptor : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val body = request.body
        if (body == null || !isBulkProofOrPreparation(request)) return chain.proceed(request)
        val oneShot = object : okhttp3.RequestBody() {
            override fun contentType() = body.contentType()
            override fun contentLength() = body.contentLength()
            override fun isOneShot() = true
            override fun writeTo(sink: okio.BufferedSink) = body.writeTo(sink)
        }
        return chain.proceed(request.newBuilder().method(request.method, oneShot).build())
    }
}

private val ACCOUNT_PASSWORD_FIELDS = setOf("password", "current_password", "new_password")

/** [request]'s JSON body when it carries a non-empty account password at its top level, else null.
 *  The LibreView connection's password is a third party's, not the account's, so it is not counted. */
internal fun accountPasswordBody(request: Request): com.google.gson.JsonObject? {
    val body = request.body ?: return null
    if (body.isOneShot() || body.contentType()?.subtype?.contains("json", ignoreCase = true) != true) return null
    if (request.url.encodedPath.contains("/integrations/")) return null
    return runCatching {
        if (body.contentLength() !in 1L..65_536L) return null
        val json = okio.Buffer().also { body.writeTo(it) }.readUtf8()
        val fields = com.google.gson.JsonParser.parseString(json).takeIf { it.isJsonObject }?.asJsonObject
            ?: return null
        fields.takeIf {
            ACCOUNT_PASSWORD_FIELDS.any { name ->
                val value = fields.get(name)
                value != null && value.isJsonPrimitive && value.asJsonPrimitive.isString && value.asString.isNotEmpty()
            }
        }
    }.getOrNull()
}

/** Whether [request]'s JSON body carries a non-empty account password at its top level. */
internal fun carriesAccountPassword(request: Request): Boolean = accountPasswordBody(request) != null

private fun localAnswer(request: Request, code: Int, detail: String): Response = Response.Builder()
    .request(request)
    .protocol(okhttp3.Protocol.HTTP_1_1)
    .code(code)
    .message(if (code == 400) "Bad Request" else "Conflict")
    .body(com.google.gson.JsonObject().apply { addProperty("detail", detail) }.toString()
        .toResponseBody("application/json".toMediaType()))
    .build()

/**
 * The guarantee behind every password-confirmed form: the password is never sent, it is proven
 * instead. A request whose JSON body carries the account password is turned, here
 * and before anything else sees it, into the web's proof: the password runs an OPAQUE exchange
 * with `POST /auth/opaque/reauth/start` on this device, and the request goes out with
 * `opaque_ceremony_id` + `opaque_ke3` where the password was (the field sent empty, or left out for
 * step-up and cancelling a held reset). A mailed sign-in code's grant moves from the form to that
 * start, the step that waits. A wrong password is found on the device and answered as
 * the server's own 400, so the forms' copy is unchanged. Nothing protected is sent when:
 * - the body is an email change with the password still in it (the form uses
 *   [com.dossiermd.security.OpaqueAccount.emailChange]): a local 409;
 * - the account uses a Secret Key, which the app cannot ask for mid-form yet: a local 409 with
 *   [com.dossiermd.security.OpaqueAccount.SECRET_KEY_UNAVAILABLE];
 * - the exchange could not run: the server's own refusal of the start, or a transport failure.
 * Passkey-only proofs carry no password and pass. [send] runs one request through the main client
 * (which brings the bearer); the nested requests carry no password, so they pass this guard.
 * TWIN: iOS Data/ApiService.swift `encodeBody` over an `AccountPasswordBody` ↔ web
 * lib/opaqueAccount.ts `passwordProofFields`.
 */
internal class OpaquePasswordProofInterceptor(
    private val baseUrl: String,
    private val send: (Request) -> Response,
) : Interceptor {
    private val gson = AppGson
    private val json = "application/json".toMediaType()

    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val fields = accountPasswordBody(request)
        if (fields == null) return chain.proceed(request)
        val path = request.url.encodedPath
        if (path.endsWith("/auth/change-email")) {
            return localAnswer(request, 409, com.dossiermd.security.OpaqueAccount.EMAIL_CHANGE_NOT_PREPARED)
        }
        val password = com.dossiermd.security.OpaqueAccount.passwordIn(fields) ?: return chain.proceed(request)
        // Any surprise in the exchange (an HTML page from a proxy, a JSON body without `ke2`) is a
        // failure to ask, never an unchecked exception: OkHttp would rethrow that on its own thread.
        val outcome = try {
            prove(request, fields, password)
        } catch (e: IOException) {
            throw e
        } catch (e: RuntimeException) {
            throw IOException("The password proof could not be prepared", e)
        }
        return when (outcome) {
            is Response -> outcome
            else -> chain.proceed(outcome as Request)
        }
    }

    /** The proven request, or the answer that ends the call here. */
    private fun prove(request: Request, fields: com.google.gson.JsonObject, password: String): Any {
        val path = request.url.encodedPath
        val keys = get("auth/vault-keys") { return it.newBuilder().request(request).build() }
        if (keys.get("has_secret_key")?.takeIf { it.isJsonPrimitive }?.asBoolean != false) {
            return localAnswer(request, 409, com.dossiermd.security.OpaqueAccount.SECRET_KEY_UNAVAILABLE)
        }
        val email = get("me") { return it.newBuilder().request(request).build() }.get("email")
            ?.takeIf { it.isJsonPrimitive }?.asString
            ?: throw IOException("DossierMD is offline")
        var refused: Response? = null
        val proof = try {
            com.dossiermd.security.OpaqueAccount.reauthProof(email, password, secretKey = null) { ke1 ->
                val started = send(
                    Request.Builder().url(baseUrl + "auth/opaque/reauth/start")
                        .post(gson.toJson(OpaqueProofStartIn(ke1, preauth_nonce = text(fields, "preauth_nonce"), attempt_grant = text(fields, "attempt_grant"))).toRequestBody(json)).build(),
                )
                if (!started.isSuccessful) {
                    refused = started
                    throw StartRefused()
                }
                started.use { gson.fromJson(it.body?.string(), OpaqueProofStartOut::class.java) }
                    ?.takeIf { !it.ceremony_id.isNullOrEmpty() && !it.ke2.isNullOrEmpty() }
                    ?: throw IOException("DossierMD is offline")
            }
        } catch (_: StartRefused) {
            return refused!!.newBuilder().request(request).build()
        } catch (_: com.dossiermd.security.OpaqueAccount.WrongPasswordException) {
            return localAnswer(request, 400, com.dossiermd.security.OpaqueAccount.WRONG_CURRENT_PASSWORD)
        }
        val proven = com.dossiermd.security.OpaqueAccount.provenBody(fields, path, proof)
        return request.newBuilder().method(request.method, proven.toString().toRequestBody(json)).build()
    }

    private fun text(fields: com.google.gson.JsonObject, name: String): String? =
        fields.get(name)?.takeIf { it.isJsonPrimitive }?.asString

    private class StartRefused : RuntimeException()

    /** GET [path] as a JSON object; a refusal is handed to [refused] (which returns), a transport
     *  failure or an unreadable answer is an [IOException]. */
    private inline fun get(path: String, refused: (Response) -> Nothing): com.google.gson.JsonObject {
        val answer = send(Request.Builder().url(baseUrl + path).get().build())
        if (!answer.isSuccessful) refused(answer)
        return answer.use {
            runCatching { com.google.gson.JsonParser.parseString(it.body?.string()).asJsonObject }.getOrNull()
        } ?: throw IOException("DossierMD is offline")
    }
}

/** Whether [request] is a deliberate keyless background write: it carries
 *  `X-DossierMD-Background-Write: 1`. The caller says so, per call; no route is keyless by its
 *  path. Such a request never carries `X-Vault-Grant`, and the marker stays on the wire, because
 *  the server takes a keyless measurement write from a session only when it reads the marker
 *  (428 `vault_locked` without it). */
private fun isBackgroundWrite(request: Request): Boolean =
    request.header(Network.BACKGROUND_WRITE_HEADER) == Network.BACKGROUND_WRITE_VALUE

/** The key scope the 428s of one request asked for (`vault_private_key_required` / `vault_pending_batches`),
 *  added up: an archive needs both. Carried as a tag on that request's re-sends alone, never stored:
 *  the next request seals the standard key. TWIN: web lib/api.ts escalatedGrantScope. */
/** The one family whose keys [request] may carry: the one in its path, else the one its body names
 *  ([NamesFamily]). Null: it goes out, and is sent again, without keys. */
internal fun addressedFamilyId(request: Request): String? =
    com.dossiermd.security.VaultCustody.familyIdFromPath(request.url.encodedPath)
        ?: request.tag(retrofit2.Invocation::class.java)?.arguments()
            ?.firstNotNullOfOrNull { (it as? NamesFamily)?.family_id }
            ?.lowercase(java.util.Locale.ROOT)

private class VaultGrantScope(val includePrivate: Boolean, val includeBlindSeeds: Boolean)

/** The login a request was sent under ([TokenStore.loginGeneration]). A 401 stands only once that login
 *  has ended; an app lock is not an ending. TWIN: iOS ApiService.execute. */
private class LoginTag(val login: Int)

/** The OPAQUE ceremonies a signed-in login runs: they need its bearer, unlike sign-in and sign-up. */
private val OPAQUE_SIGNED_IN_PATHS = listOf("/auth/opaque/reauth/", "/auth/opaque/change-password/")

/** Attaches the bearer token to every call except the auth endpoints. */
private class AuthInterceptor(private val tokens: TokenStore) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val keysAtSend = com.dossiermd.ui.PrivateOmitted.arrivals
        val rawRequest = chain.request()
        val isBackgroundWrite = isBackgroundWrite(rawRequest)
        // Any other value is not the marker (the server reads only "1"): drop it and send the
        // request as an ordinary keyed one.
        val request = if (!isBackgroundWrite && rawRequest.header(Network.BACKGROUND_WRITE_HEADER) != null) {
            rawRequest.newBuilder().removeHeader(Network.BACKGROUND_WRITE_HEADER).build()
        } else {
            rawRequest
        }
        val path = request.url.encodedPath
        if (path.endsWith("/auth/refresh") || path.endsWith("/auth/vault-epoch") ||
            (path.contains("/auth/opaque/") && !OPAQUE_SIGNED_IN_PATHS.any { path.contains(it) }) ||
            path.contains("/auth/recovery-escrow/") || path.endsWith(CLIENT_POLICY_PATH)
        ) {
            return chain.proceed(request)
        }
        val owner = when (val state = runBlocking { tokens.credentialState() }) {
            is CredentialLoadState.Present -> state.owner
            is CredentialLoadState.RefreshOnly -> state.owner
            is CredentialLoadState.Unavailable -> throw IOException("DossierMD is offline")
            // The screens behind the app lock stay composed. Without this their reads would go out
            // with no session, and the refusals would replace what the person was doing.
            is CredentialLoadState.Locked ->
                if (tokens.lockedInPlace) throw com.dossiermd.data.offline.AppLockedException() else null
            else -> null
        }
        val login = LoginTag(tokens.loginGeneration())
        // TWIN: ApiService.execute. Logout must revoke with usable access even if refresh is blocked.
        if (!path.endsWith("/auth/logout") && owner != null &&
            (owner.access == null || tokens.hasPendingRefresh() || tokens.requiresRefreshSignIn())) {
            when (tokens.refreshSession(owner)) {
                is TokenStore.RefreshResult.Refreshed -> Unit
                else -> throw IOException("DossierMD is offline")
            }
        }
        val access = owner?.let { tokens.accessForOwnerChecked(it) }
        val authed = if (access != null) {
            val builder = request.newBuilder()
                .header("Authorization", "Bearer $access")
                .tag(TokenStore.RefreshOwner::class.java, owner)
                .tag(LoginTag::class.java, login)
            if (isBackgroundWrite) {
                // Background uploads are write-only and NEVER attach X-Vault-Grant. The
                // marker itself rides on, so the server takes the write keyless.
                builder.removeHeader("X-Vault-Grant")
            } else if (request.header("X-Vault-Grant") == null) {
                com.dossiermd.security.VaultCustody.grantHeaderForRequest(
                    rawPath = path,
                    method = request.method,
                    bearerToken = access,
                    originUrl = request.url.toString(),
                    context = tokens.appContext,
                    familyId = addressedFamilyId(request),
                )?.let { builder.header("X-Vault-Grant", it) }
            }
            builder.build()
        } else if (isBackgroundWrite) {
            request.newBuilder().removeHeader("X-Vault-Grant").build()
        } else {
            request
        }
        val response = chain.proceed(authed)
        response.header("X-Vault-Epoch")?.let {
            com.dossiermd.security.VaultCustody.cacheEpochFromHeader(
                it,
                response.header("Date"),
                tokens.appContext,
                originUrl = authed.url.toString(),
            )
        }
        // Each code is answered once, so a server that keeps asking cannot make a loop.
        var answer = response
        var scope = VaultGrantScope(includePrivate = false, includeBlindSeeds = false)
        val answeredCodes = mutableSetOf<String>()
        while (!isBackgroundWrite && answer.code == 428) {
            val liveRequest = answer.request
            val liveBearer = liveRequest.header("Authorization")
                ?.removePrefix("Bearer ")
                ?.trim()
                ?.takeIf { it.isNotEmpty() }
                ?: access
                ?: break
            if (!isExportOrder(liveRequest) &&
                (isBulkProofOrPreparation(liveRequest) || liveRequest.body?.isOneShot() == true)
            ) break
            val addressedFamilyId = addressedFamilyId(liveRequest)
            var detailFamilyId: String? = null
            var retryCode: String? = null
            var expectedKeyEpoch: Int? = null
            var actualKeyEpoch: Int? = null
            val canRetryGrant = runCatching {
                val peeked = answer.peekBody(16_384).string()
                val detail = com.google.gson.JsonParser.parseString(peeked)
                    .takeIf { it.isJsonObject }?.asJsonObject?.get("detail")
                    ?.takeIf { it.isJsonObject }?.asJsonObject
                val code = detail?.get("code")?.takeIf { it.isJsonPrimitive }?.asString
                retryCode = code
                detailFamilyId = detail?.get("family_id")
                    ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
                    ?.trim()?.lowercase(java.util.Locale.ROOT)?.takeIf { it.isNotEmpty() }
                detail?.get("vault_epoch")?.takeIf { it.isJsonObject }?.let { epObj ->
                    com.dossiermd.security.VaultCustody.cacheEpochFromHeader(
                        epObj.toString(),
                        answer.header("Date"),
                        tokens.appContext,
                        originUrl = liveRequest.url.toString(),
                    )
                }
                // Only a hint for "did the refresh get far enough"; the wrap's own checks decide.
                expectedKeyEpoch = detail?.get("expected_key_epoch")
                    ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }?.asInt
                actualKeyEpoch = detail?.get("actual_key_epoch")
                    ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }?.asInt
                code == "vault_grant_stale" || code == "vault_locked" ||
                    code == "vault_private_key_required" || code == "vault_pending_batches" ||
                    code == VAULT_KEY_EPOCH_CODE
            }.getOrDefault(false)
            val code = retryCode
            // ONLY send keys for the family the original request addressed. If detail.family_id
            // names a different family (or the request addressed no family), send NO keys.
            if (!canRetryGrant || code == null || addressedFamilyId == null ||
                (detailFamilyId != null && detailFamilyId != addressedFamilyId) || !answeredCodes.add(code)
            ) break
            // The family's key moved on: refresh THAT family's bundle once, through the unlock
            // path, before the keyed re-send below. No newer bundle, no re-send.
            if (code == VAULT_KEY_EPOCH_CODE) {
                // Buffered and closed first, so the refresh can use this call.
                answer = keysChangedIfEpochMismatch(answer)
                // One read at a time: a page's reads are refused together, and the first one's answer
                // (new keys, or the question for the password) serves them all.
                val refreshed = synchronized(keyRefresh) {
                    refreshFamilyKeys(chain, liveRequest, addressedFamilyId, expectedKeyEpoch, actualKeyEpoch).also {
                        if (!it) askForPassword(owner, addressedFamilyId, expectedKeyEpoch)
                    }
                }
                if (!refreshed) break
            }
            scope = VaultGrantScope(
                includePrivate = scope.includePrivate || code == "vault_private_key_required",
                includeBlindSeeds = scope.includeBlindSeeds || code == "vault_pending_batches",
            )
            val retryGrant = com.dossiermd.security.VaultCustody.grantHeaderForRequest(
                rawPath = liveRequest.url.encodedPath,
                method = liveRequest.method,
                bearerToken = liveBearer,
                originUrl = liveRequest.url.toString(),
                context = tokens.appContext,
                includePrivate = scope.includePrivate,
                includeBlindSeeds = scope.includeBlindSeeds,
                familyId = addressedFamilyId,
            ) ?: break
            answer.close()
            // The tag lets a 401 refresh of this re-send ([TokenAuthenticator]) seal the same scope.
            val retried = liveRequest.newBuilder()
                .header("X-Vault-Grant", retryGrant)
                .tag(VaultGrantScope::class.java, scope)
                .build()
            answer = chain.proceed(retried)
            answer.header("X-Vault-Epoch")?.let {
                com.dossiermd.security.VaultCustody.cacheEpochFromHeader(
                    it,
                    answer.header("Date"),
                    tokens.appContext,
                    originUrl = retried.url.toString(),
                )
            }
        }
        notePrivateOmitted(answer, keysAtSend)
        return keysChangedIfEpochMismatch(answer)
    }

    /** Whether this read left private entries out, for the line its page shows. */
    private fun notePrivateOmitted(answer: Response, keysAtSend: Int) {
        if (!answer.isSuccessful) return
        val request = answer.request
        val path = request.url.encodedPath
        val hubId = if (!path.endsWith("/hub-data")) null else runCatching {
            val body = okio.Buffer().also { request.body?.writeTo(it) }.readUtf8()
            com.google.gson.JsonParser.parseString(body).asJsonObject.get("hub_id")?.asString
        }.getOrNull()
        if (request.method != "GET" && hubId == null) return
        com.dossiermd.ui.PrivateOmitted.note(
            path + request.url.encodedQuery?.let { "?$it" }.orEmpty(),
            omitted = answer.header(com.dossiermd.ui.PRIVATE_OMITTED_HEADER) == "1",
            hubId = hubId,
            sentAt = keysAtSend,
        )
    }

    /** Only the password opens the new copy of a real family's keys. Not for a login that ended
     *  meanwhile, nor when this phone already holds the keys the server named. */
    private fun askForPassword(owner: TokenStore.RefreshOwner?, familyId: String, expected: Int?) {
        val held = com.dossiermd.security.VaultCustody.heldKeyEpoch(familyId)
        if (owner == null || (held != null && expected != null && held >= expected)) return
        tokens.withSessionGeneration(owner.generation) {
            VaultUnlockPrompt.raise(familyId, expected ?: ((held ?: 0) + 1))
        }
    }

    /**
     * One `GET auth/vault-keys` for the session that sent [request], then
     * [com.dossiermd.security.VaultCustody.refreshFamilyBundle] for [familyId]. True only when a
     * NEWER bundle is now held (and reaches the server's [expected] epoch when it named one). Any
     * failure is false: nothing is cleared, no other family's bundle changes. Once per request.
     */
    private fun refreshFamilyKeys(chain: Interceptor.Chain, request: Request, familyId: String, expected: Int?, sent: Int?): Boolean = runCatching {
        fun farEnough(held: Int?) = held != null && (expected == null || held >= expected)
        // [sent] (the server's `actual_key_epoch`) only skips a fetch another request already
        // made: the bundle held now is newer than the one this request was sealed with.
        val already = com.dossiermd.security.VaultCustody.heldKeyEpoch(familyId)
        if (sent != null && already != null && already > sent) return@runCatching farEnough(already)
        // The fetch before this one already found that only the password opens them.
        if (expected != null && VaultUnlockPrompt.knows(familyId, expected)) return@runCatching false
        val path = request.url.encodedPath
        // A new API key or AI assistant connection names its family in the body, not the path.
        val api = Regex("/(families|me)/").find(path)?.range?.first ?: return@runCatching false
        val keysRequest = request.newBuilder()
            .url(request.url.newBuilder().encodedPath(path.substring(0, api) + "/auth/vault-keys").query(null).build())
            .method("GET", null)
            .removeHeader("X-Vault-Grant")
            .removeHeader("Idempotency-Key")
            .build()
        val vaultKeys = chain.proceed(keysRequest).use { answer ->
            if (!answer.isSuccessful) return@runCatching false
            AppGson.fromJson(answer.body.string(), VaultKeysOut::class.java)
        } ?: return@runCatching false
        val appLock = runBlocking { tokens.biometricEnabled() || tokens.pinLockEnabled() }
        val held = com.dossiermd.security.VaultCustody.refreshFamilyBundle(vaultKeys, familyId, tokens.appContext, appLock)
        farEnough(held)
    }.getOrDefault(false)

    private val keyRefresh = Any()
}

/**
 * A 428 `vault_key_epoch_mismatch` that leaves the auth interceptor is one this device could not
 * answer (no newer bundle, or the re-send was refused the same way): it keeps its status and code,
 * so the replay drain still reads "awaits vault keys", and says [VAULT_KEYS_CHANGED]. Every other
 * response passes untouched. Never a session end. TWIN: iOS Data/ApiService.swift.
 */
internal fun keysChangedIfEpochMismatch(response: Response): Response {
    if (response.code != VAULT_KEY_EPOCH_STATUS ||
        response.header("Content-Type")?.contains("json", ignoreCase = true) != true) return response
    val raw = runCatching { response.peekBody(16_384).string() }.getOrNull()
    if (!isVaultKeyEpochMismatch(response.code, raw)) return response
    val body = com.google.gson.JsonParser.parseString(raw).asJsonObject
    body.getAsJsonObject("detail").addProperty("message", VAULT_KEYS_CHANGED)
    response.close()
    return response.newBuilder()
        .removeHeader("Content-Length")
        .body(body.toString().toResponseBody("application/json".toMediaType()))
        .build()
}

/** GET /families/{id}/backup and GET /families/{id}/archive build the WHOLE zip before sending a
 *  byte (app/api/data.py), so the 10 s read timeout below fired while the server was still
 *  building it: a sizeable unit could not be downloaded at all, and every attempt still spent one
 *  of the six exports an hour. POST /families/{id}/archive/import is the same
 *  shape: it answers once the whole merge has committed, so an import the server went on to finish
 *  failed on the phone, and the retry got 409 `archive_already_imported` and offered "Import
 *  anyway", a second copy. Web gives it the long budget already (a FormData body, api.ts).
 *
 *  Measurement batches likewise answer after encrypting and committing up to 2,000 readings,
 *  and Inbox filing and private part preview wait for pre-commit malware scans.
 *  A meal-photo estimate waits for the vision model, ~40 s on a CPU (server `ai_vision_timeout`).
 *  Creating a record explanation and asking whether one can be made wait for the AI provider (12 s,
 *  and a create up to 5 s more for a busy family): these two get the form-write deadline, 20 s.
 *  These routes wait longer, and only for the answer to START. Once the headers are
 *  in, the body goes back on the ordinary read timeout, so a connection that dies silently
 *  mid-download (a NAT drop, no RST) still fails in 10 s and not 5 minutes. So here
 *  [OfflinePolicy.LONG_REQUEST_DEADLINE_MS] bounds the server's work, not the whole transfer: a big
 *  archive on a slow link that keeps moving keeps downloading. The client timeouts stay global (a
 *  pre-built export job streams at once, and an ordinary read must still give up at 10 s). iOS
 *  twin: the per-request `timeoutInterval` on `downloadBackup` / `downloadArchive` and on
 *  `importArchive` (through `multipartRequest`'s `timeout`), `fileInboxItem`, `inboxPart`,
 *  `estimateFood`, `createExplanation` and `explanationCapability` in ApiService.swift. */
private class LongDownloadTimeoutInterceptor : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val segments = request.url.pathSegments
        val wholeZip = request.method == "GET" && segments.size >= 3 &&
            segments[segments.size - 3] == "families" && segments.last() in setOf("backup", "archive")
        val measurementCsv = request.method == "GET" && request.url.encodedPath.endsWith("/measurements/export.csv")
        val archiveImport = request.method == "POST" && segments.size >= 4 &&
            segments[segments.size - 4] == "families" && segments[segments.size - 2] == "archive" &&
            segments.last() == "import"
        val measurementBatch = request.method == "POST" && segments.size >= 4 &&
            segments[segments.size - 4] == "families" && segments[segments.size - 2] == "measurements" &&
            segments.last() == "batch"
        val inboxFiling = request.method == "POST" && segments.size >= 5 &&
            segments[segments.size - 5] == "families" && segments[segments.size - 3] == "inbox" &&
            segments.last() == "file"
        val inboxPreview = request.method == "GET" && segments.size >= 6 &&
            segments[segments.size - 6] == "families" && segments[segments.size - 4] == "inbox" &&
            segments[segments.size - 2] == "parts"
        val sharedPhoto = request.method == "GET" && segments.last() == "content" &&
            request.url.queryParameter("for_sharing") == "true"
        val foodEstimate = request.method == "POST" && segments.size >= 3 &&
            segments[segments.size - 3] == "families" && segments.last() == "food-estimate"
        val explanationProvider = segments.size >= 3 && (
            request.method == "POST" && segments[segments.size - 3] == "families" && segments.last() == "record-explanations" ||
                request.method == "GET" && segments[segments.size - 2] == "record-explanations" && segments.last() == "capability")
        val firstByteMs = when {
            wholeZip || measurementCsv || archiveImport || measurementBatch || inboxFiling || inboxPreview || sharedPhoto || foodEstimate -> OfflinePolicy.LONG_REQUEST_DEADLINE_MS
            explanationProvider -> OfflinePolicy.FORM_WRITE_DEADLINE_MS
            else -> return chain.proceed(request)
        }
        val response = chain
            .withReadTimeout(firstByteMs.toInt(), java.util.concurrent.TimeUnit.MILLISECONDS)
            .proceed(request)
        // The body's reads run on this same timeout (the socket's for HTTP/1, the stream's for
        // HTTP/2), which only this exchange uses: the next one on the connection sets its own.
        response.body.source().timeout()
            .timeout(chain.readTimeoutMillis().toLong(), java.util.concurrent.TimeUnit.MILLISECONDS)
        return response
    }
}

/** On 401, refresh with the stored refresh token — ONE refresh however many calls 401'd at once
 *  ([TokenStore.refreshOnce]) — and retry; if DOSSIERMD rejects the refresh token, clear the
 *  session (the UI observes this as "logged out"); if the refresh could not reach DossierMD, fail
 *  the call as offline. */
private class TokenAuthenticator(
    private val tokens: TokenStore,
) : Authenticator {
    override fun authenticate(route: Route?, response: Response): Request? {
        response.header("X-Vault-Epoch")?.let {
            com.dossiermd.security.VaultCustody.cacheEpochFromHeader(
                it,
                response.header("Date"),
                tokens.appContext,
                originUrl = response.request.url.toString(),
            )
        }
        // Only retry calls that were authenticated (refresh itself has no header).
        if (response.request.header("Authorization") == null) return null
        // Revocation is never contingent on rotating a refresh credential.
        if (response.request.url.encodedPath.endsWith("/auth/logout")) return null
        // TWIN: iOS ApiService.execute. Proofs, preparations and acknowledgements need explicit retry.
        if (isBulkProofOrPreparation(response.request)) return null
        if (responseCount(response) >= 2) return null
        val owner = response.request.tag(TokenStore.RefreshOwner::class.java)
            ?: tokens.refreshOwner()?.takeIf { response.request.header("Authorization") == "Bearer ${it.access}" }
            ?: run {
                if (runBlocking { tokens.credentialState() } is CredentialLoadState.Unavailable) {
                    response.close()
                    throw IOException("DossierMD is offline")
                }
                return null
            }
        val current = accessForOwner(owner, response) ?: return null
        if (current != owner.access) return rebuildWithFreshBearer(response.request, current)
        try {
            when (tokens.refreshSession(owner)) {
                is TokenStore.RefreshResult.Refreshed -> Unit
                is TokenStore.RefreshResult.Refused -> {
                    if (tokens.isRejectionFor(owner)) return null
                    throw IOException("DossierMD is offline")
                }
                else -> throw IOException("DossierMD is offline")
            }
        } catch (e: InterruptedIOException) {
            // Do not read DataStore on an interrupted waiter: runBlocking can throw outside
            // OkHttp's IOException boundary. Its shared refresh continues for the other callers.
            if (e.cause is InterruptedException) Thread.currentThread().interrupt()
            response.close()
            throw e
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
            response.close()
            throw InterruptedIOException("interrupted waiting for the token refresh").apply { initCause(e) }
        } catch (e: RefreshDeferredIOException) {
            response.close()
            // A delayed old-owner denial must not reach or poison a replacement session.
            if (tokens.refreshOwner() != owner) throw IOException("DossierMD is offline")
            throw e
        } catch (e: Exception) {
            response.close()
            throw IOException("DossierMD is offline")
        }
        val access = accessForOwner(owner, response) ?: return null
        if (access == owner.access) {
            // Unchanged: the refresh failed without DossierMD ending the session. Causes: no
            // network, a 5xx, an appliance's HTML 401/403, or an answer with no tokens in it.
            // Handing back the 401 we were called with told every caller that DossierMD had
            // answered 401, as its own JSON, which OfflinePolicy.isUnreachable refuses. So the read
            // skipped the vault and a quick-log was refused rather than queued, at the one moment
            // those paths exist for. Fail as offline instead: one of OfflinePolicy.OFFLINE_SENTINELS,
            // with no cause. An HttpException anywhere in the chain reads as a session rejection,
            // and quickLog refuses to queue one.
            response.close()
            throw IOException("DossierMD is offline")
        }
        return rebuildWithFreshBearer(response.request, access)
    }

    private fun rebuildWithFreshBearer(request: Request, newAccess: String): Request {
        val builder = request.newBuilder()
            .header("Authorization", "Bearer $newAccess")
        if (isBackgroundWrite(request)) {
            // The marker is still on the request, so the retry stays the same keyless write.
            builder.removeHeader("X-Vault-Grant")
            return builder.build()
        }
        // A 428 retry that widened its grant keeps that scope across the refresh (and only it).
        val scope = request.tag(VaultGrantScope::class.java)
        val freshGrant = com.dossiermd.security.VaultCustody.grantHeaderForRequest(
            rawPath = request.url.encodedPath,
            method = request.method,
            bearerToken = newAccess,
            originUrl = request.url.toString(),
            context = tokens.appContext,
            includePrivate = scope?.includePrivate == true,
            includeBlindSeeds = scope?.includeBlindSeeds == true,
            familyId = addressedFamilyId(request),
        )
        if (freshGrant != null) {
            builder.header("X-Vault-Grant", freshGrant)
        } else {
            builder.removeHeader("X-Vault-Grant")
        }
        return builder.build()
    }

    // Null only when the owner's login is over. A failed read, an app lock or an ending that may
    // still be undone must not return the 401: callers delete saved copies on DossierMD's own 401.
    private fun accessForOwner(owner: TokenStore.RefreshOwner, response: Response): String? {
        val access = try { tokens.accessForOwnerChecked(owner) } catch (_: Exception) {
            throw IOException("DossierMD is offline")
        }
        if (access == null && response.request.tag(LoginTag::class.java)?.login == tokens.loginGeneration()) {
            response.close()
            throw IOException("DossierMD is offline")
        }
        return access
    }

    private fun responseCount(response: Response): Int {
        var count = 1
        var prior = response.priorResponse
        while (prior != null) {
            count++
            prior = prior.priorResponse
        }
        return count
    }
}

object Network {
    /** Marks a write-only background upload, and is SENT: the server takes a keyless
     *  measurement write from a signed-in session only when the request carries this header with
     *  [BACKGROUND_WRITE_VALUE] (`POST …/measurements` and `POST …/measurements/batch`; 428
     *  `vault_locked` without it, and it is ignored when the request carries keys). A marked
     *  request never carries `X-Vault-Grant` and is never re-sent with keys on a 428. No route is
     *  keyless by its path: a caller that does not pass the marker sends keys like any other
     *  write. The server still refuses a keyless `overwrite` of a custom series
     *  (`metric_type = "other"`), which is why [needsVaultKeysToReplace] rows travel keyed.
     *  TWIN: iOS `ApiService.backgroundWriteHeader`; server `app/security/grant_context.py`. */
    const val BACKGROUND_WRITE_HEADER = "X-DossierMD-Background-Write"

    /** The marker's only value; any other is not the marker. The device-sync uploaders pass it on
     *  their measurement batches ([ApiService.batch] / [ApiService.batchDevice]); iOS
     *  `ApiService.batch` sends the same. */
    const val BACKGROUND_WRITE_VALUE = "1"

    /** Keep the main and dedicated refresh services together for repository/authenticator wiring.
     *  [build] also exposes both clients so dispatcher separation can be tested under load. */
    class Clients internal constructor(
        val api: OkHttpClient,
        val refresh: OkHttpClient,
        val service: ApiService,
        internal val refreshService: ApiService,
        internal val baseUrl: String,
    )

    /** Build a client against the CURRENT [ApiEnvironment]. The environment can only change
     *  while logged out (the picker lives on the auth screens); the switch rebuilds the client
     *  via [com.dossiermd.DossierMDApp.switchEnvironment] before any login call. */
    fun create(tokens: TokenStore): ApiService = build(tokens).service

    internal fun build(tokens: TokenStore, baseUrl: String = ApiEnvironment.baseUrl): Clients {
        // The refresh gets its OWN client, with its own dispatcher and no authenticator of its
        // own. An Authenticator runs on a thread that is still counted as a running call for that
        // host and then `runBlocking`s on the refresh POST — so on the shared client the refresh
        // queued behind the very calls that were waiting for it, and the app stayed wedged until
        // it was force-quit. It keeps ClientIdInterceptor for parity, not for the server:
        // /auth/refresh ignores the device headers (see the interceptor's kdoc), but the web twin
        // sends them on its refresh too (`clientHeaders()`, web/src/lib/api.ts), and a refresh
        // that looked different on one client is a difference someone would have to explain.
        val refreshClient = OkHttpClient.Builder()
            .connectTimeout(10, java.util.concurrent.TimeUnit.SECONDS)
            .readTimeout(10, java.util.concurrent.TimeUnit.SECONDS)
            .writeTimeout(10, java.util.concurrent.TimeUnit.SECONDS)
            // A whole-call bound HERE, unlike the main client below. This client carries one small
            // POST and nothing long, and every 401 in the app waits on it (TokenStore.refreshOnce).
            // Its socket timeouts apply per read and per route, and DNS is not covered at all. So a
            // refresh started on a network that had stopped routing could hold every waiting call,
            // and that call's main-client permit, with no ceiling, even after all of them had given
            // up. READ_DEADLINE_MS is the outer bound on a screen read: a refresh still running past
            // it serves no screen that is waiting, and ending it lets the next 401 start afresh.
            .callTimeout(OfflinePolicy.READ_DEADLINE_MS, java.util.concurrent.TimeUnit.MILLISECONDS)
            .addInterceptor(ClientSignalInterceptor())
            .addInterceptor(ClientIdInterceptor(tokens))
            .addInterceptor(logging())
            // A refresh is a single call, and simultaneous 401s share one (TokenStore.refreshOnce).
            // The ceiling is only a backstop against a burst of refreshes for DIFFERENT owners
            // (a re-login racing an old session's 401s); nothing here waits on the main client,
            // so queueing on this dispatcher can never deadlock.
            .dispatcher(Dispatcher().apply { maxRequests = 8; maxRequestsPerHost = 8 })
            .build()
        val refreshService = apiService(refreshClient, baseUrl)
        tokens.configureRefresh(refreshService, baseUrl)
        var proofClient: OkHttpClient? = null
        val client = OkHttpClient.Builder()
            // OkHttp's own defaults, stated explicitly so they're a decision rather than an
            // accident. Deliberately NO `callTimeout`: it is the only OkHttp timeout that can't
            // be relaxed per call, and this one client also carries document/photo uploads,
            // archive + backup downloads and the assistant — all of which legitimately run long.
            // The overall bound therefore lives at the call sites that block a user, as a
            // coroutine deadline (OfflinePolicy.SESSION_DEADLINE_MS / READ_DEADLINE_MS), which
            // Retrofit turns into a real Call.cancel().
            .connectTimeout(10, java.util.concurrent.TimeUnit.SECONDS)
            .readTimeout(10, java.util.concurrent.TimeUnit.SECONDS)
            .writeTimeout(10, java.util.concurrent.TimeUnit.SECONDS)
            // OkHttp's default is maxRequestsPerHost = 5, and one host is all this app has. The
            // More tab alone starts seven concurrent summary reads (MoreSummaries.kt), one of
            // which fans out three more, so the default queued reads behind each other — and, with
            // the refresh sharing this dispatcher, queued the token refresh behind the calls that
            // were waiting for it, wedging the app until force-quit.
            .dispatcher(Dispatcher().apply { maxRequests = 64; maxRequestsPerHost = 24 })
            // First: an account password is turned into its proof before anything else reads the body.
            .addInterceptor(
                OpaquePasswordProofInterceptor(
                    baseUrl = baseUrl,
                    send = { proofClient!!.newCall(it).execute() },
                ),
            )
            .addInterceptor(ClientSignalInterceptor())
            .addInterceptor(ClientIdInterceptor(tokens))
            .addInterceptor(AuthInterceptor(tokens))
            .addInterceptor(StepUpNoReplayInterceptor())
            .addInterceptor(LongDownloadTimeoutInterceptor())
            .addInterceptor(logging())
            .authenticator(TokenAuthenticator(tokens))
            .build()
        proofClient = client
        return Clients(client, refreshClient, apiService(client, baseUrl), refreshService, baseUrl)
    }

    private fun logging() = HttpLoggingInterceptor().apply {
        level = if (BuildConfig.DEBUG) {
            HttpLoggingInterceptor.Level.BASIC
        } else {
            HttpLoggingInterceptor.Level.NONE
        }
    }

    private fun apiService(client: OkHttpClient, baseUrl: String): ApiService = Retrofit.Builder()
        .baseUrl(baseUrl)
        .client(client)
        .addConverterFactory(GsonConverterFactory.create(AppGson))
        .build()
        .create(ApiService::class.java)
}
