package com.dossiermd.ui

import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.peekErrorDetail
import com.google.gson.JsonElement

/*
 * The report recipient's local shape check and the server field-error map.
 * TWIN: web lib/reportRecipients.ts ↔ iOS UI/ReportRecipients.swift, pinned by ONE fixture,
 * tests/fixtures/report_recipients_v1.json (ReportRecipientsTest.kt ↔ reportRecipients.test.ts ↔
 * ReportScheduleValidationTests.swift). The server stays the full validator and normaliser; this
 * only stops an obviously malformed address before a schedule attempt (and its key) exists.
 * Whitespace is the fixture's explicit code-point set (JavaScript's \s / trim set) — never
 * Kotlin trim()/isWhitespace/\s, whose Unicode tables differ from the other clients'.
 */

const val REPORT_RECIPIENT_ERROR = "Enter an email address, such as doctor@example.com."

/** The fixture's `whitespace` code points, byte-identical with the web and iOS twins. */
private val RECIPIENT_WHITESPACE: Set<Char> = intArrayOf(
    9, 10, 11, 12, 13, 32, 160, 5760,
    8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, 8202,
    8232, 8233, 8239, 8287, 12288, 65279,
).map { it.toChar() }.toSet()

private fun isRecipientWhitespace(c: Char) = c in RECIPIENT_WHITESPACE

/** Trim by the fixture set only (the web `String.prototype.trim`). Every member is in the BMP. */
fun trimRecipient(value: String): String {
    var start = 0
    var end = value.length
    while (start < end && isRecipientWhitespace(value[start])) start++
    while (end > start && isRecipientWhitespace(value[end - 1])) end--
    return value.substring(start, end)
}

/** `^[^<>]*<([^<>]+)>$`: the address inside a single display-name wrapper, else null. */
private fun wrappedAddress(trimmed: String): String? {
    if (!trimmed.endsWith('>')) return null
    val open = trimmed.indexOf('<')
    if (open < 0 || trimmed.indexOf('>') != trimmed.length - 1) return null
    val inner = trimmed.substring(open + 1, trimmed.length - 1)
    return inner.takeIf { it.isNotEmpty() && '<' !in it }
}

/** `^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$` with \s = the fixture set. */
private fun plausibleAddress(address: String): Boolean {
    if (address.any { isRecipientWhitespace(it) || it == '<' || it == '>' }) return false
    val at = address.indexOf('@')
    if (at <= 0 || address.indexOf('@', at + 1) >= 0) return false
    val domain = address.substring(at + 1)
    // Some '.' with at least one character on each side (the greedy regex's backtracking).
    return (1 until domain.length - 1).any { domain[it] == '.' }
}

/** The fixed inline error, or null. Control characters anywhere in the RAW value refuse first;
 *  a blank value refuses only when [required]. The submitted value is never rewritten here. */
fun reportRecipientError(value: String, required: Boolean): String? {
    if (value.any { it.code <= 0x1F || it.code == 0x7F }) return REPORT_RECIPIENT_ERROR
    val trimmed = trimRecipient(value)
    if (trimmed.isEmpty()) return if (required) REPORT_RECIPIENT_ERROR else null
    val address = wrappedAddress(trimmed) ?: trimmed
    return if (plausibleAddress(address)) null else REPORT_RECIPIENT_ERROR
}

private fun isString(e: JsonElement?, expected: String) =
    e != null && e.isJsonPrimitive && e.asJsonPrimitive.isString && e.asString == expected

/** Only DossierMD's JSON 422 whose LIST detail holds an item located exactly at
 *  ["body","recipient_email"]. msg/input/ctx are never read, so they are never shown. */
fun recipientValidationError(status: Int, json: Boolean, detail: JsonElement?): String? {
    if (status != 422 || !json || detail == null || !detail.isJsonArray) return null
    val located = detail.asJsonArray.any { item ->
        val loc = item.takeIf { it.isJsonObject }?.asJsonObject?.get("loc")
        loc != null && loc.isJsonArray && loc.asJsonArray.size() == 2 &&
            isString(loc.asJsonArray[0], "body") && isString(loc.asJsonArray[1], "recipient_email")
    }
    return if (located) REPORT_RECIPIENT_ERROR else null
}

/** The recipient field error of a failed request, read from a buffered copy of its body (the
 *  same reader as [reviewRefusalOf]); a proxy/HTML 422 or any other failure is null. */
fun recipientValidationError(error: Throwable): String? {
    val http = generateSequence(error) { it.cause }.take(8)
        .filterIsInstance<retrofit2.HttpException>().firstOrNull() ?: return null
    if (!OfflinePolicy.isApiRejection(http, setOf(422))) return null
    return recipientValidationError(http.code(), true, peekErrorDetail(http))
}
