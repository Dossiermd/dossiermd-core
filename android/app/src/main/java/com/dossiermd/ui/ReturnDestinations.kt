package com.dossiermd.ui

import java.io.ByteArrayOutputStream
import java.net.URI
import java.net.URLDecoder
import java.net.URLEncoder
import java.nio.ByteBuffer
import java.nio.CharBuffer
import java.nio.charset.CodingErrorAction

// TWIN: web/src/lib/returnDestinations.ts ↔ app/services/return_destinations.py
// ↔ iOS App/ReturnDestinations.swift. tests/fixtures/return_destinations_v1.json pins parity.
private const val RETURN_ORIGIN = "https://return.invalid"
private const val ID = "[A-Za-z0-9-]{1,128}"
private val TOKEN = Regex("^[A-Za-z0-9_-]{1,64}$")
private val HUB = Regex("^(?:$ID|r%3A$ID%3A[0-9]+)$")
private val EXACT = setOf("caregiver", "security", "api-keys", "plan", "health", "history", "connections",
    "calendar", "support", "inbox", "journal", "cycle", "intimacy", "measurements", "medications", "nutrition")
private val DETAIL = setOf("log", "support", "person", "journal", "cycle", "intimacy", "inbox", "document", "condition", "measurements")

private fun unsafeCharacter(value: String): Boolean = value.any { it.code <= 31 || it.code in 127..159 || it == '\\' }

private fun decodePathCopy(raw: String): String {
    val bytes = ByteArrayOutputStream()
    var index = 0
    while (index < raw.length) {
        if (raw[index] == '%') {
            require(index + 2 < raw.length)
            val pair = raw.substring(index + 1, index + 3)
            require(pair.all { it in '0'..'9' || it in 'a'..'f' || it in 'A'..'F' })
            bytes.write(pair.toInt(16))
            index += 3
        } else {
            val end = raw.indexOf('%', index).takeIf { it >= 0 } ?: raw.length
            bytes.write(raw.substring(index, end).toByteArray(Charsets.UTF_8))
            index = end
        }
    }
    return Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
        .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes.toByteArray())).toString()
}

// A nullable internal result distinguishes a valid Home from a refused OS input.
private fun validatedPath(raw: String?, origin: String): String? {
    if (raw.isNullOrEmpty() || raw.trim { it.isWhitespace() || it == '\uFEFF' } != raw ||
        unsafeCharacter(raw) || !raw.startsWith("/") || raw.startsWith("//")) return null
    return try {
        val encoded = Charsets.UTF_8.newEncoder().onMalformedInput(CodingErrorAction.REPORT).encode(CharBuffer.wrap(raw))
        if (encoded.remaining() > 2048 || unsafeCharacter(decodePathCopy(raw))) return null
        val rawPath = raw.substringBefore('#').substringBefore('?')
        val decoded = decodePathCopy(rawPath)
        if (Regex("%(?:2f|3f|23)", RegexOption.IGNORE_CASE).containsMatchIn(rawPath) || decoded.contains('%') ||
            decoded.startsWith("//") || decoded.split('/').any { it == "." || it == ".." }) return null
        val base = URI(origin)
        if (base.scheme !in setOf("http", "https") || base.host == null || base.rawUserInfo != null ||
            base.rawPath !in listOf("", "/") || base.rawQuery != null || base.rawFragment != null) return null
        val path = rawPath.replace(Regex("%3a", RegexOption.IGNORE_CASE), "%3A")
        val key = path.removePrefix("/")
        val parts = key.split('/')
        val name = parts[0]
        val detail = parts.size == 2 && Regex("^$ID$").matches(parts[1])
        if (!(path == "/" || key in EXACT || (detail && name in DETAIL) ||
                (name in setOf("sleep", "assessments") && (parts.size == 1 || detail)) ||
                (name == "hubs" && parts.size == 2 && HUB.matches(parts[1])))) return null
        val beforeHash = raw.substringBefore('#')
        val pairs = beforeHash.substringAfter('?', "").split('&').filter { it.isNotEmpty() }.map {
            URLDecoder.decode(it.substringBefore('='), "UTF-8") to URLDecoder.decode(it.substringAfter('=', ""), "UTF-8")
        }
        fun single(key: String): String? = pairs.filter { it.first == key }.singleOrNull()?.second
        val query = linkedMapOf<String, String>()
        when (name) {
            "sleep" -> if (single("log") == "true") query["log"] = "true" else return null
            "assessments" -> {
                val take = single("take")?.takeIf { TOKEN.matches(it) } ?: return null
                query["take"] = take
            }
            "condition", "hubs" -> if (single("do") == "checkin") query["do"] = "checkin"
            "measurements" -> single("metric")?.takeIf { TOKEN.matches(it) }?.let { query["metric"] = it }
        }
        val result = path + if (query.isEmpty()) "" else "?" + query.entries.joinToString("&") {
            URLEncoder.encode(it.key, "UTF-8") + "=" + URLEncoder.encode(it.value, "UTF-8")
        }
        // TWIN: all four policies bound the canonical output as well as the input.
        if (result.toByteArray(Charsets.UTF_8).size > 2048) return null
        val resolved = base.resolve(result)
        if (resolved.scheme == base.scheme && resolved.rawAuthority == base.rawAuthority && resolved.rawUserInfo == null) result else null
    } catch (_: IllegalArgumentException) { null
    } catch (_: java.nio.charset.CharacterCodingException) { null }
}

internal fun safeAppPath(raw: String?, origin: String): String = validatedPath(raw, origin) ?: "/"

internal fun pendingNavDestination(route: String?): String? {
    if (route.isNullOrEmpty() || route.startsWith("/")) return null
    val safe = validatedPath("/$route", RETURN_ORIGIN) ?: return null
    return if (safe == "/") "home" else safe.removePrefix("/")
}
