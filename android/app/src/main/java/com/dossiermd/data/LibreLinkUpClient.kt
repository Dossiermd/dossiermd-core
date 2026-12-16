package com.dossiermd.data

import java.security.MessageDigest
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject

/**
 * On-device LibreLinkUp (Abbott LibreView) CGM client.
 *
 * This is the **primary** LibreView path: the pull runs on the
 * user's own phone, from their own IP, and their LibreView password never leaves the device
 * (sealed in the Keystore — see [CgmCredentialStore]). Readings are POSTed to our backend via
 * the ordinary `/measurements/batch` seam. Contrast the *server-pull* connector
 * (`app/services/libreview.py`) which stores the credentials server-side and pulls from a
 * single server IP — the reason on-device exists.
 *
 * This is a **1:1 port of `app/services/libreview.py`** — keep the two in lockstep: the
 * login → version-920 handshake → regional-redirect → account-id → connections → graph flow,
 * the FactoryTimestamp-is-UTC / Timestamp-is-local rule, and the `[a-z0-9]{2,10}` region
 * guard (SSRF defence: the region is interpolated into the request host).
 *
 * The pure helpers ([hostForRegion], [parseLibreTs], [readingTs], [buildGlucoseDrafts]) are
 * top-level so they're unit-tested without a network (see CgmMappingTest / LibreLinkUpClientTest).
 */
class LibreLinkUpException(message: String) : Exception(message)

/** One glucose sample as reported by LibreLinkUp (raw mg/dL — conversion happens at ingest). */
data class GlucoseReading(val measuredAt: Instant, val valueMgdl: Double)

/** Result of a pull: the readings, the region LibreLinkUp resolved us to (may differ from what
 *  we sent, after a regional redirect) and the followed patient they belong to, so the caller can
 *  persist both for next time. */
data class GlucosePull(val readings: List<GlucoseReading>, val region: String?, val patientId: String)

// Which followed patient a connection imports. A LibreLinkUp account lists EVERY patient it
// follows (a parent following two children is ordinary), so taking the first one filed one
// person's glucose under another person. A connection pins the patient it was made for and
// refuses to guess. Byte-identical twins: `app/services/libreview.py` (NOT_FOLLOWING,
// PATIENT_AMBIGUOUS, PATIENT_GONE, select_patient) and iOS `Data/LibreLinkUpClient.swift`.
const val NOT_FOLLOWING =
    "Connected to LibreView, but this account isn't following any Libre patient. " +
        "LibreLinkUp only shares data with followers: in the LibreLink (patient) app, go to " +
        "Connected Apps → LibreLinkUp and invite this account's email, then sync again. " +
        "(To pull your own sensor you'll need a separate follower email — an account can't " +
        "follow itself.)"
const val PATIENT_AMBIGUOUS =
    "This LibreLinkUp account follows more than one person, so DossierMD can't tell whose " +
        "glucose to import. Connect a LibreLinkUp follower account that follows only this person."
const val PATIENT_GONE =
    "This LibreLinkUp account no longer follows the person it was connected for, so nothing " +
        "was imported. Disconnect LibreView and connect it again."

/**
 * The followed patient whose glucose this connection imports. [pinned] is the patient the
 * connection was made for. Without one, only an account that follows exactly one patient is
 * unambiguous; anything else throws rather than guess — a misattributed glucose reading is worse
 * than a missing one.
 */
fun selectPatient(patientIds: List<String>, pinned: String?): String {
    val ids = patientIds.filter { it.isNotBlank() }
    if (ids.isEmpty()) throw LibreLinkUpException(NOT_FOLLOWING)
    if (!pinned.isNullOrBlank()) {
        if (pinned in ids) return pinned
        throw LibreLinkUpException(PATIENT_GONE)
    }
    if (ids.size == 1) return ids[0]
    throw LibreLinkUpException(PATIENT_AMBIGUOUS)
}

private const val DEFAULT_HOST = "api.libreview.io"
private const val DEFAULT_VERSION = "4.16.0"

// LibreLinkUp Android-app handshake headers (required, or the API 4xxs).
// NOTE: deliberately NO `accept-encoding` header (the Python/httpx client sets one, but httpx
// decodes gzip itself). OkHttp adds `Accept-Encoding: gzip` AND transparently decompresses the
// response *only when the caller doesn't set the header* (OkHttp 4.x BridgeInterceptor). Setting
// it here would disable that and leave the gzip body undecoded → JSON parse fails on every real
// pull. The server still sees gzip requested (OkHttp adds it), so the wire handshake is unchanged.
private val BASE_HEADERS = mapOf(
    "cache-control" to "no-cache",
    "connection" to "Keep-Alive",
    "content-type" to "application/json",
    "product" to "llu.android",
)
private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()
private val REGION_RE = Regex("[a-z0-9]{2,10}")

/**
 * Build the regional API host, refusing any region that isn't a bare lowercase-alnum token —
 * so a value interpolated into the host (from the user OR Abbott's redirect) can't inject a
 * different authority/path. Mirrors `app/services/libreview.py:_host_for_region`.
 */
fun hostForRegion(region: String?): String {
    if (region.isNullOrEmpty()) return DEFAULT_HOST
    if (!REGION_RE.matches(region)) {
        throw LibreLinkUpException("LibreView returned an unexpected region")
    }
    return "api-$region.libreview.io"
}

// FactoryTimestamp is genuinely UTC; the plain Timestamp is device-LOCAL and is only stamped
// UTC as an approximate fallback (better an approximate time than none) — mirrors the Python.
private val TS_FORMATS = listOf(
    DateTimeFormatter.ofPattern("M/d/yyyy h:mm:ss a", Locale.US),
    DateTimeFormatter.ofPattern("M/d/yyyy h:mm a", Locale.US),
)

/** Parse a LibreView timestamp as UTC ("M/d/yyyy h:mm[:ss] a"), or null if unparseable. */
fun parseLibreTs(s: String?): Instant? {
    val v = s?.trim().orEmpty()
    if (v.isEmpty()) return null
    for (fmt in TS_FORMATS) {
        val parsed = runCatching { LocalDateTime.parse(v, fmt) }.getOrNull()
        if (parsed != null) return parsed.toInstant(ZoneOffset.UTC)
    }
    return null
}

/** Prefer the UTC FactoryTimestamp; fall back to the local Timestamp only if it's missing. */
fun readingTs(item: JSONObject): Instant? =
    parseLibreTs(item.optString("FactoryTimestamp").ifBlank { null })
        ?: parseLibreTs(item.optString("Timestamp").ifBlank { null })

// Match the server's future-timestamp grace (MeasurementCreate._not_in_future = now + 5 min): drop
// only readings the batch endpoint would reject, so our drafts equal the stored set and the
// watermark (max draft) is provably the max stored — never poisoned by a far-future reading.
// This grace is right HERE because the timestamps come from Abbott's server clock. The pushed
// broadcast path deliberately does NOT reuse it — see GlucoseBroadcast.parseGlucodataBroadcast.
private const val FUTURE_GRACE_MS = 5 * 60 * 1000L

/**
 * Convert a LibreLinkUp pull into `/measurements/batch` drafts, mirroring the storage rules in
 * `app/services/libreview.py:sync_integration` ↔ iOS Data/LibreLinkUpClient.swift:
 *  - dedupe by **minute** (the "current" reading normally repeats the last graph point), and
 *    **truncate the timestamp to the minute** so the batch endpoint's EXACT-timestamp `overwrite`
 *    match agrees with our minute-level dedup — a re-post (watermark reset / reinstall) then
 *    overwrites the same row instead of adding a second reading in that minute even if the minute's
 *    representative shifted seconds between polls;
 *  - drop readings **in the future** ([nowMillis]) — a clock-skewed or blank-FactoryTimestamp
 *    reading (fell back to a device-local Timestamp stamped UTC) would be rejected by the server
 *    (>5 min future) yet still poison the watermark and hide every later reading;
 *  - keep only readings newer than [watermark] (epoch millis of the last one we posted), so a
 *    periodic poller re-posting LibreLinkUp's ~12h graph window sends just the new samples;
 *  - retain original mg/dL without rounding; the server alone derives canonical mmol/L;
 *  - `overwrite = true` so a re-post is idempotent (delete-then-insert the same minute row).
 *
 * Pure (clock injected via [nowMillis]) so it's unit-tested without a device. Twin of the backend
 * dedup/original-value logic. Canonical conversion: app/services/measurement.py write_measurement_value.
 */
fun buildGlucoseDrafts(
    readings: List<GlucoseReading>,
    memberId: String,
    watermark: Long?,
    nowMillis: Long = System.currentTimeMillis(),
): List<MeasurementCreate> {
    val byMinute = LinkedHashMap<Long, GlucoseReading>()
    for (r in readings) {
        val minuteKey = r.measuredAt.epochSecond / 60L
        if (minuteKey !in byMinute) byMinute[minuteKey] = r
    }
    val floor = watermark ?: Long.MIN_VALUE
    return byMinute.values
        .map { it.measuredAt.truncatedTo(ChronoUnit.MINUTES) to it.valueMgdl }
        .filter { (minute, _) -> val ms = minute.toEpochMilli(); ms > floor && ms <= nowMillis + FUTURE_GRACE_MS }
        .sortedBy { (minute, _) -> minute }
        .map { (minute, mgdl) ->
            MeasurementCreate(
                member_id = memberId,
                metric_type = "blood_glucose",
                value = mgdl,
                unit = "mg/dL",
                measured_at = DateTimeFormatter.ISO_INSTANT.format(minute),
                source = "device",
                overwrite = true,
            )
        }
}

class LibreLinkUpClient(
    private val http: OkHttpClient = defaultClient(),
    // Injected so tests can point every region at a MockWebServer; production resolves the
    // real regional host through the SSRF-guarded [hostForRegion].
    private val baseUrlFor: (String?) -> HttpUrl = { region ->
        "https://${hostForRegion(region)}/".toHttpUrl()
    },
) {
    companion object {
        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(20, TimeUnit.SECONDS)
            .readTimeout(20, TimeUnit.SECONDS)
            .callTimeout(30, TimeUnit.SECONDS)
            // The LibreLinkUp regional redirect is an in-band JSON body, never an HTTP 3xx; keep
            // HTTP redirects off so nothing can bounce the request to another host (mirrors the
            // Python client's follow_redirects=False).
            .followRedirects(false)
            .followSslRedirects(false)
            .build()
    }

    private fun accountId(userId: String): String =
        MessageDigest.getInstance("SHA-256").digest(userId.toByteArray())
            .joinToString("") { "%02x".format(it) }

    private fun headers(version: String, token: String? = null, userId: String? = null): Map<String, String> {
        val h = BASE_HEADERS.toMutableMap()
        h["version"] = version
        if (token != null) h["authorization"] = "Bearer $token"
        // Newer LibreLinkUp requires the sha256 of the raw user-id string (not the email).
        if (userId != null) h["account-id"] = accountId(userId)
        return h
    }

    /** If LibreLinkUp rejected the client version (status 920), the required version. */
    private fun minVersion(body: JSONObject): String? =
        if (body.optInt("status", 0) == 920) {
            body.optJSONObject("data")?.optString("minimumVersion")?.ifBlank { null }
        } else {
            null
        }

    private suspend fun request(url: HttpUrl, headers: Map<String, String>, jsonBody: JSONObject?): JSONObject =
        withContext(Dispatchers.IO) {
            val builder = Request.Builder().url(url)
            headers.forEach { (k, v) -> builder.header(k, v) }
            if (jsonBody != null) builder.post(jsonBody.toString().toRequestBody(JSON_MEDIA))
            val response = try {
                http.newCall(builder.build()).execute()
            } catch (e: Exception) {
                throw LibreLinkUpException("could not reach LibreView")
            }
            response.use {
                if (it.code >= 500) throw LibreLinkUpException("LibreView is unavailable (${it.code})")
                val text = it.body?.string().orEmpty()
                if (text.isBlank()) JSONObject() else runCatching { JSONObject(text) }
                    .getOrElse { throw LibreLinkUpException("LibreView returned an unexpected response") }
            }
        }

    /** Log in (with a single version-920 retry). Returns (token, userId, region); a regional
     *  redirect yields (null, null, region) so the caller re-logs in at the new host. */
    private suspend fun login(base: HttpUrl, email: String, password: String): Triple<String?, String?, String?> {
        val loginUrl = base.newBuilder().addPathSegments("llu/auth/login").build()
        val creds = JSONObject().put("email", email).put("password", password)
        suspend fun post(version: String) = request(loginUrl, headers(version), creds)

        var body = post(DEFAULT_VERSION)
        minVersion(body)?.let { body = post(it) }
        val data = body.optJSONObject("data") ?: JSONObject()
        if (data.optBoolean("redirect") && !data.optString("region").isNullOrBlank()) {
            return Triple(null, null, data.optString("region"))
        }
        val token = data.optJSONObject("authTicket")?.optString("token")?.ifBlank { null }
        val userId = data.optJSONObject("user")?.optString("id")?.ifBlank { null }
        if (token == null || userId == null) {
            throw LibreLinkUpException("login failed — check your LibreView email and password")
        }
        return Triple(token, userId, data.optString("region").ifBlank { null })
    }

    /** Log in and pull the recent glucose graph of the pinned (or only) followed patient — see
     *  [selectPatient]. Throws [LibreLinkUpException] on any problem. */
    suspend fun fetchGlucose(
        email: String,
        password: String,
        region: String? = null,
        patientId: String? = null,
    ): GlucosePull {
        var resolvedRegion = region
        var base = baseUrlFor(resolvedRegion)
        var (token, userId, redirect) = login(base, email, password)
        if (token == null && !redirect.isNullOrBlank()) { // follow the regional redirect once
            resolvedRegion = redirect
            base = baseUrlFor(resolvedRegion)
            val retry = login(base, email, password)
            token = retry.first; userId = retry.second
        }
        if (token == null || userId == null) {
            throw LibreLinkUpException("login failed — check your LibreView email and password")
        }

        var version = DEFAULT_VERSION
        val connUrl = base.newBuilder().addPathSegments("llu/connections").build()
        var conns = request(connUrl, headers(version, token, userId), null)
        minVersion(conns)?.let { // client too old — adopt the server's minimum and retry
            version = it
            conns = request(connUrl, headers(version, token, userId), null)
        }

        // An empty list means this account follows no Libre patient: LibreLinkUp only exposes
        // patients you FOLLOW, so your own sensor isn't returned to your own account. Surface
        // that clearly rather than reporting a silent empty sync.
        // Only a string id counts, as in the server and iOS twins (optString would stringify a number).
        val chosen = selectPatient(connectionPatients(conns).map { (it.opt("patientId") as? String).orEmpty() }, patientId)

        val graphUrl = base.newBuilder()
            .addPathSegments("llu/connections").addPathSegment(chosen).addPathSegment("graph").build()
        val graph = request(graphUrl, headers(version, token, userId), null)
        val gdata = graph.optJSONObject("data") ?: JSONObject()
        val readings = ArrayList<GlucoseReading>()
        val history = gdata.optJSONArray("graphData")
        if (history != null) {
            for (i in 0 until history.length()) {
                val p = history.optJSONObject(i) ?: continue
                appendReading(readings, p)
            }
        }
        gdata.optJSONObject("connection")?.optJSONObject("glucoseMeasurement")?.let {
            appendReading(readings, it)
        }
        return GlucosePull(readings, resolvedRegion, chosen)
    }

    private fun appendReading(out: MutableList<GlucoseReading>, item: JSONObject) {
        val ts = readingTs(item) ?: return
        // optDouble returns the default for a missing key, an explicit JSON null (sensor-gap rows),
        // or a non-numeric value — so we skip all three, matching the Python's `v is not None`.
        val value = item.optDouble("ValueInMgPerDl", Double.NaN)
        if (value.isNaN()) return
        out.add(GlucoseReading(ts, value))
    }

    // `data` is normally a list of patients you follow; some accounts/regions return a single
    // object, or an empty/error shape — handle all of them (mirrors the Python).
    private fun connectionPatients(conns: JSONObject): List<JSONObject> {
        conns.optJSONArray("data")?.let { arr ->
            return (0 until arr.length()).mapNotNull { arr.optJSONObject(it) }
        }
        val obj = conns.optJSONObject("data")
        if (obj != null && obj.optString("patientId").isNotBlank()) return listOf(obj)
        return emptyList()
    }
}
