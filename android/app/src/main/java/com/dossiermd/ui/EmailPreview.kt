package com.dossiermd.ui

// .eml preview parse — a line-for-line port of web `parseEmail` (web/src/lib/documents.ts).
// Twins: web/src/lib/documents.ts parseEmail · ios/DossierMD/UI/EmailPreview.swift parseEmail.
// Pinned on the canonical E1–E9 vectors in web documents.test.ts ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift.
// Linear HTML passes and JavaScript whitespace match the web algorithm; `emailPreviewText` (mobile-only) is the web DocumentPreview's
// inline head+body composition.

data class ParsedEmail(val headers: Map<String, String>, val body: String, val truncated: Boolean = false)

/** The most body text an .eml preview lays out, in UTF-16 code units: the whole body went
 *  into one Compose `Text`, and a multi-megabyte one froze the UI thread. A cut never splits a
 *  surrogate pair. TWIN: web `EMAIL_PREVIEW_MAX_CHARS` / `PREVIEW_SHORTENED_NOTE` (lib/documents.ts)
 *  ↔ iOS UI/EmailPreview.swift — byte-identical. */
const val EMAIL_PREVIEW_MAX_CHARS = 100_000
const val PREVIEW_SHORTENED_NOTE = "Preview shortened. Download the original to read all of it."

private val BLANK_LINE = Regex("\r?\n\r?\n")
private val LEADING_BLANK_LINE = Regex("^\r?\n\r?\n")
private val FOLD = Regex("\r?\n[ \t]+")
private val LINE_BREAK = Regex("\r?\n")
private const val JS_SPACE = "[\\u0009-\\u000D\\u0020\\u00A0\\u1680\\u2000-\\u200A\\u2028\\u2029\\u202F\\u205F\\u3000\\uFEFF]"
private val BOUNDARY = Regex("boundary=\"?([^\";]+)\"?", RegexOption.IGNORE_CASE)
private val PLAIN_PART = Regex("content-type:${JS_SPACE}*text/plain", RegexOption.IGNORE_CASE)
private val HTML_PART = Regex("content-type:${JS_SPACE}*text/html", RegexOption.IGNORE_CASE)
private val SOFT_BREAK = Regex("=\r?\n")
private val MANY_NEWLINES = Regex("\n{3,}")

/** Light RFC-822 parse for previewing an .eml: key headers (lower-cased names; a later
 *  duplicate wins) + a best-effort plain-text body (prefers a text/plain MIME part; strips a
 *  simple HTML part otherwise). */
fun parseEmail(raw: String, checkCancellation: () -> Unit = {}): ParsedEmail {
    checkCancellation()
    val sep = BLANK_LINE.find(raw)?.range?.first ?: -1
    val headerBlock = if (sep >= 0) raw.substring(0, sep) else raw
    var body = if (sep >= 0) LEADING_BLANK_LINE.replaceFirst(raw.substring(sep), "") else ""
    val unfolded = FOLD.replace(headerBlock, " ")
    val headers = LinkedHashMap<String, String>()
    for (line in unfolded.split(LINE_BREAK)) {
        checkCancellation()
        // One forward scan per region, with cancellation inside a single long header.
        var colon = -1
        for (i in line.indices) {
            if (i % 1024 == 0) checkCancellation()
            val c = line[i]
            if (c == ':') { colon = i; break }
            if (c != '-' && c !in 'A'..'Z' && c !in 'a'..'z') break
        }
        if (colon <= 0) continue
        var valueStart = colon + 1
        while (valueStart < line.length && isJsSpace(line[valueStart])) {
            if (valueStart % 1024 == 0) checkCancellation()
            valueStart++
        }
        var valid = true
        for (i in valueStart until line.length) {
            if (i % 1024 == 0) checkCancellation()
            if (line[i] == '\n' || line[i] == '\r' || line[i] == '\u2028' || line[i] == '\u2029') {
                valid = false
                break
            }
        }
        if (valid) headers[line.substring(0, colon).lowercase()] = line.substring(valueStart)
    }
    val boundary = headers["content-type"]?.let { BOUNDARY.find(it)?.groupValues?.get(1) }
    if (!boundary.isNullOrEmpty()) {
        val parts = body.split("--$boundary")
        val plain = parts.firstOrNull { PLAIN_PART.containsMatchIn(it) }
        val chosen = plain ?: parts.firstOrNull { HTML_PART.containsMatchIn(it) } ?: ""
        val partSep = BLANK_LINE.find(chosen)?.range?.first ?: -1
        body = if (partSep >= 0) chosen.substring(partSep) else chosen
    }
    body = emailHtmlText(body, checkCancellation)
    body = MANY_NEWLINES.replace(SOFT_BREAK.replace(body, "").replace("&nbsp;", " "), "\n\n").trim(::isJsSpace)
    checkCancellation()
    val truncated = body.length > EMAIL_PREVIEW_MAX_CHARS
    if (truncated) {
        body = body.substring(0, if (body[EMAIL_PREVIEW_MAX_CHARS - 1].isHighSurrogate()) EMAIL_PREVIEW_MAX_CHARS - 1 else EMAIL_PREVIEW_MAX_CHARS)
    }
    return ParsedEmail(headers, body, truncated)
}

/** ECMAScript WhiteSpace + LineTerminator, excluding Unicode-only whitespace such as U+0085. */
private fun isJsSpace(c: Char): Boolean = c in '\u0009'..'\u000d' || c == ' ' || c == '\u00a0' ||
    c == '\u1680' || c in '\u2000'..'\u200a' || c == '\u2028' || c == '\u2029' ||
    c == '\u202f' || c == '\u205f' || c == '\u3000' || c == '\ufeff'

/** Same three linear HTML passes as web emailHtmlText; check the owning coroutine in every pass. */
private fun emailHtmlText(body: String, checkCancellation: () -> Unit): String {
    var scanned = 0
    fun checkpoint() { if (scanned++ % 1024 == 0) checkCancellation() }
    var lastClose = body.length - 1
    while (lastClose >= 0 && body[lastClose] != '>') { checkpoint(); lastClose-- }
    var hasTag = false
    for (i in 0 until (lastClose - 1).coerceAtLeast(0)) {
        checkpoint()
        val letter = body[i + 1].code or 32
        if (body[i] == '<' && letter in 97..122) { hasTag = true; break }
    }
    if (!hasTag) return body
    fun markerAt(at: Int, marker: String): Boolean {
        if (at + marker.length > body.length) return false
        for (k in marker.indices) {
            val code = body[at + k].code
            if ((if (code in 65..90) code + 32 else code) != marker[k].code) return false
        }
        return true
    }
    val styles = StringBuilder()
    var styleStart = -1
    var copied = 0
    var i = 0
    while (i < body.length) {
        checkpoint()
        if (styleStart < 0 && markerAt(i, "<style")) styleStart = i
        else if (styleStart >= 0 && markerAt(i, "</style>")) {
            styles.append(body, copied, styleStart)
            copied = i + 8
            styleStart = -1
            i += 7
        }
        i++
    }
    styles.append(body, copied, body.length)
    val withoutStyles = styles.toString()
    val text = StringBuilder()
    var tagStart = -1
    copied = 0
    for (j in withoutStyles.indices) {
        checkpoint()
        if (tagStart < 0 && withoutStyles[j] == '<' && j + 1 < withoutStyles.length && withoutStyles[j + 1] != '>') tagStart = j
        else if (tagStart >= 0 && withoutStyles[j] == '>') {
            text.append(withoutStyles, copied, tagStart).append(' ')
            copied = j + 1
            tagStart = -1
        }
    }
    text.append(withoutStyles, copied, withoutStyles.length)
    checkCancellation()
    return text.toString()
}

/** The text the web DocumentPreview shows for an email: From/To/Date/Subject lines (only those
 *  present, in that order), a blank line, then the body — and [PREVIEW_SHORTENED_NOTE] when the
 *  body was cut. */
fun emailPreviewText(parsed: ParsedEmail): String {
    val head = listOf("from", "to", "date", "subject")
        .filter { !parsed.headers[it].isNullOrEmpty() }
        .joinToString("\n") { "${it.replaceFirstChar { c -> c.uppercase() }}: ${parsed.headers[it]}" }
    return listOf(head, parsed.body, if (parsed.truncated) PREVIEW_SHORTENED_NOTE else "")
        .filter { it.isNotEmpty() }.joinToString("\n\n")
}
