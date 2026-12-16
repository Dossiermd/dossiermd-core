package com.dossiermd.data

// TWIN: iOS Data/ServerAddress.swift. The own-server entry on the sign-in screen: how a typed
// address becomes an API base URL ([normalizeServerAddress]) and every string it shows
// ([ServerAddressCopy]). Both read tests/fixtures/server_address_v1.json (ServerAddressTest.kt ↔
// ServerAddressTests.swift). Change both together.

import com.dossiermd.BuildConfig
import okhttp3.Interceptor
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.util.concurrent.TimeUnit

object ServerAddressCopy {
    const val own_server_label = "Your own server"
    const val dialog_title = "Connect to your own server"
    const val dialog_body = "Enter the address of a DossierMD server. The app checks it before you sign in."
    const val address_label = "Server address"
    const val address_placeholder = "health.example.org"
    const val trust_warning = "Only connect to a server that you run or trust. Whoever runs it holds your health records."
    const val connect = "Connect"
    const val checking = "Checking the server…"
    const val cancel = "Cancel"
    const val error_empty = "Enter your server's address."
    const val error_https_required = "Your server must use https."
    const val error_invalid = "That doesn't look like a server address. Enter one like health.example.org."

    fun errorUnreachable(host: String) =
        "Couldn't reach a DossierMD server at $host. Check the address and try again."

    fun signingInTo(host: String) = "Signing in to $host"
}

/** A typed server address, read. [Ok] carries the API base URL (always `https://host[:port]/api/`)
 *  and the host to show; [Invalid] the reason, `empty` / `https_required` / `invalid`. */
sealed class ServerAddress {
    data class Ok(val baseUrl: String, val host: String) : ServerAddress()
    data class Invalid(val error: String) : ServerAddress() {
        val message: String get() = when (error) {
            "empty" -> ServerAddressCopy.error_empty
            "https_required" -> ServerAddressCopy.error_https_required
            else -> ServerAddressCopy.error_invalid
        }
    }
}

/**
 * Read a typed server address. ASCII whitespace around it is dropped; with no scheme `https://`
 * is assumed, and any other scheme is refused. Only a server at the root of its origin is
 * supported (the web app is served there too), so the path may be empty, `/`, `/api` or `/api/`.
 * No user info, query or fragment. The host is ASCII letters, digits and hyphens in dot-separated
 * labels (an IPv4 address fits; IPv6 literals and non-ASCII names do not); an optional port is
 * 1–65535, and 443 is dropped.
 */
fun normalizeServerAddress(input: String): ServerAddress {
    val s = input.trim { it == ' ' || it == '\t' || it == '\n' || it == '\r' }
    if (s.isEmpty()) return ServerAddress.Invalid("empty")
    val schemeEnd = s.indexOf("://")
    val rest = if (schemeEnd >= 0) {
        if (s.substring(0, schemeEnd).lowercase() != "https") return ServerAddress.Invalid("https_required")
        s.substring(schemeEnd + 3)
    } else s
    val invalid = ServerAddress.Invalid("invalid")
    if (rest.any { it.code !in 0x21..0x7E || it == '@' || it == '?' || it == '#' }) return invalid
    val slash = rest.indexOf('/')
    val authority = if (slash >= 0) rest.substring(0, slash) else rest
    val path = if (slash >= 0) rest.substring(slash) else ""
    if (path !in setOf("", "/", "/api", "/api/")) return invalid
    val parts = authority.split(':')
    if (parts.size > 2) return invalid
    val host = parts[0].lowercase()
    val label = Regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
    if (host.isEmpty() || host.length > 253 || !host.split('.').all { label.matches(it) }) return invalid
    var port: Int? = null
    if (parts.size == 2) {
        val p = parts[1]
        if (p.isEmpty() || p.length > 5 || !p.all { it in '0'..'9' }) return invalid
        port = p.toInt().takeIf { it in 1..65535 } ?: return invalid
        if (port == 443) port = null
    }
    val shown = if (port != null) "$host:$port" else host
    return ServerAddress.Ok("https://$shown/api/", shown)
}

/** The host to show for an API base URL `https://host[:port]/api/`. */
fun serverHost(baseUrl: String): String =
    baseUrl.substringAfter("://").substringBefore('/')

/** The most a server-address check reads of the answer: a policy is a few hundred bytes, and a
 *  host the person typed must not make the phone hold an unbounded body. TWIN: iOS `maxProbeBytes`. */
const val MAX_PROBE_BYTES = 64 * 1024

/**
 * Whether [baseUrl] answers like a DossierMD server: the public `GET client-policy` returns 200
 * with a JSON object holding `minimum_versions` (ADR-0062). Sends no credentials and follows no
 * redirect, so a check never lands on a host the person did not type. Reads at most
 * [MAX_PROBE_BYTES]; a longer answer is not one. False on any failure.
 */
fun probeServer(baseUrl: String, client: OkHttpClient = probeClient): Boolean = try {
    client.newCall(Request.Builder().url(baseUrl + CLIENT_POLICY_PATH.removePrefix("/")).get().build())
        .execute().use { response ->
            val source = response.body?.source()
            response.code == 200 && source != null && !source.request(MAX_PROBE_BYTES + 1L) &&
                com.google.gson.JsonParser.parseString(source.readUtf8())
                    .asJsonObject.get("minimum_versions")?.isJsonObject == true
        }
} catch (_: Exception) {
    false
}

private val probeClient: OkHttpClient by lazy {
    OkHttpClient.Builder()
        .followRedirects(false)
        .followSslRedirects(false)
        .callTimeout(10, TimeUnit.SECONDS)
        .addInterceptor(ProbeSignalInterceptor())
        .build()
}

/** The client signal headers only ([clientSignalHeaders]). The probe asks a host the person typed,
 *  not the server they use, so its 426 must not raise [ClientUpgradeState] the way
 *  [ClientSignalInterceptor] does: that answer is just "not a server this app can use". TWIN: iOS
 *  `ServerProbe` stamps the headers and never raises the state. */
private class ProbeSignalInterceptor : Interceptor {
    private val headers = clientSignalHeaders(BuildConfig.VERSION_NAME)

    override fun intercept(chain: Interceptor.Chain): Response {
        val builder = chain.request().newBuilder()
        headers.forEach { (name, value) -> builder.header(name, value) }
        return chain.proceed(builder.build())
    }
}
