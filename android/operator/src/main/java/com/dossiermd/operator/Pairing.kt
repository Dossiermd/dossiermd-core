package com.dossiermd.operator

import com.dossiermd.BuildConfig
import java.net.URLDecoder
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** What the console's pairing QR code says. */
data class Pairing(val origin: String, val email: String, val code: String)

private const val PAIRING_PREFIX = "dossiermd-operator:pair?"
private val PAIRING_CODE = Regex("[A-Za-z0-9_-]{43}")

/** TWIN: admin/src/lib/phonePairing.ts writes it; tests/fixtures/operator_pairing_v1.json pins both. */
fun parsePairing(text: String): Pairing? {
    if (!text.startsWith(PAIRING_PREFIX) || text.length > 1024) return null
    val pairs = text.removePrefix(PAIRING_PREFIX).split("&").map { it.split("=", limit = 2) }
    if (pairs.any { it.size != 2 } || pairs.map { it[0] } != listOf("v", "origin", "email", "code")) return null
    val (version, origin, email, code) = try {
        pairs.map { URLDecoder.decode(it[1], "UTF-8") }
    } catch (_: IllegalArgumentException) {
        return null
    }
    if (version != "1" || consoleOrigin(origin) != origin || email.isBlank() || !isPairingCode(code)) return null
    return Pairing(origin, email, code)
}

fun isPairingCode(code: String) = PAIRING_CODE.matches(code)

/**
 * The origin of a typed or scanned console address, as a browser writes it, or null. `https://` is
 * assumed. Anything beyond the origin is refused, so the host that is shown is the host that is used.
 */
fun consoleOrigin(address: String, allowLoopback: Boolean = BuildConfig.DEBUG): String? {
    val typed = address.trim()
    val url = (if ("://" in typed) typed else "https://$typed").toHttpUrlOrNull() ?: return null
    if (url.username.isNotEmpty() || url.password.isNotEmpty() || url.encodedPath != "/" ||
        url.query != null || url.fragment != null
    ) return null
    // A debug build may use the development console through `adb reverse`.
    if (!url.isHttps && !(allowLoopback && url.host == "localhost")) return null
    return url.toString().removeSuffix("/")
}

/** The host to show, with a port when it isn't the usual one. */
fun consoleHost(origin: String): String = origin.substringAfter("://")
