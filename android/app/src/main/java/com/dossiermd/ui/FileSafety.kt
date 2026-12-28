package com.dossiermd.ui

import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import java.util.Locale

// Twin: app/services/file_safety.py ↔ web/src/lib/fileSafety.ts ↔ ios UI/FileSafety.swift.
// classifyFile AND safeFileName change together. Identification never grants scan approval.
const val FILE_SIGNATURE_BYTES = 65_536
const val UNSUPPORTED_PREVIEW_COPY = "This file cannot be previewed. Download it to open it with a compatible app."
data class FileSafety(val contentType: String, val suffix: String, val previewKind: String,
    val disposition: String, val scanEligible: Boolean = true)
val BINARY_SAFETY = FileSafety("application/octet-stream", "bin", "unsupported", "attachment")
private val fileTypes = mapOf(
    "png" to FileSafety("image/png", "png", "image", "inline"),
    "jpg" to FileSafety("image/jpeg", "jpg", "image", "inline"),
    "jpeg" to FileSafety("image/jpeg", "jpg", "image", "inline"),
    "webp" to FileSafety("image/webp", "webp", "image", "inline"),
    "gif" to FileSafety("image/gif", "gif", "image", "inline"),
    "bmp" to FileSafety("image/bmp", "bmp", "image", "inline"),
    // Named, but never inline: only Safari can draw it in a browser.
    "heic" to FileSafety("image/heic", "heic", "unsupported", "attachment"),
    "heif" to FileSafety("image/heic", "heic", "unsupported", "attachment"),
    "pdf" to FileSafety("application/pdf", "pdf", "pdf", "inline"),
    "txt" to FileSafety("text/plain", "txt", "text", "inline"),
    "csv" to FileSafety("text/csv", "txt", "text", "inline"),
    "md" to FileSafety("text/markdown", "txt", "text", "inline"),
    "log" to FileSafety("text/plain", "txt", "text", "inline"),
    "json" to FileSafety("application/json", "txt", "text", "inline"),
    "ket" to FileSafety("text/plain", "txt", "text", "inline"),
    "docx" to FileSafety("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", "docx", "attachment"),
    "rtf" to FileSafety("application/rtf", "rtf", "rtf", "attachment"),
    "eml" to FileSafety("message/rfc822", "eml", "email", "attachment"),
    "cda" to FileSafety("application/x-cdax", "cdax", "cda", "attachment"),
    "cdax" to FileSafety("application/x-cdax", "cdax", "cda", "attachment"),
    "dcm" to FileSafety("application/dicom", "dcm", "dicom", "attachment"),
    "dicom" to FileSafety("application/dicom", "dcm", "dicom", "attachment"),
)
fun fileMetadata(filename: String, declaredType: String?): FileSafety {
    val name = filename.trimEnd('.', ' ', '\t', '\r', '\n', '\u000b', '\u000c')
    if (name.any { it.code < 32 || it.code == 127 || it == '/' || it == '\\' }) return BINARY_SAFETY
    val spec = fileTypes[name.substringAfterLast('.', "").lowercase(Locale.ROOT)] ?: return BINARY_SAFETY
    val mime = (declaredType ?: "").substringBefore(';').trim(' ', '\t').lowercase(Locale.ROOT)
    val compatible = mutableSetOf("", "application/octet-stream", spec.contentType)
    if (spec.previewKind == "text") compatible.add("text/plain")
    if (spec.suffix == "heic") compatible.add("image/heif")
    if (spec.previewKind == "rtf") compatible.add("text/rtf")
    if (spec.previewKind == "cda") compatible.add("application/hl7-v3+xml")
    if (mime !in compatible) return BINARY_SAFETY
    return if (spec.previewKind == "text") spec.copy(contentType = "text/plain") else spec
}
private fun ByteArray.starts(value: String, offset: Int = 0): Boolean =
    size >= offset + value.length && value.indices.all { this[offset + it].toInt() and 255 == value[it].code }
private val fileVr = "AE AS AT CS DA DS DT FD FL IS LO LT OB OD OF OL OV OW PN SH SL SQ SS ST SV TM UC UI UL UN UR US UT UV".split(" ").toSet()
private val fileLongVr = "OB OD OF OL OV OW SQ UC UN UR UT".split(" ").toSet()
private fun dicomSignature(bytes: ByteArray): Boolean {
    val size = minOf(bytes.size, 132)
    if (bytes.starts("DICM", 128)) return true
    if (size < 8) return false
    fun number(start: Int, count: Int, little: Boolean): Long {
        var result = 0L
        for (i in 0 until count) {
            val index = if (little) start + count - 1 - i else start + i
            result = (result shl 8) or (bytes[index].toLong() and 255)
        }
        return result
    }
    for (little in listOf(true, false)) {
        val group = number(0, 2, little); val element = number(2, 2, little)
        if (group != 2L && group != 8L) continue
        val vr = String(bytes, 4, 2, Charsets.ISO_8859_1)
        if (vr in fileVr) {
            if (vr in fileLongVr) {
                if (size >= 12 && bytes[6] == 0.toByte() && bytes[7] == 0.toByte() && number(8, 4, little) <= size - 12) return true
            } else if (number(6, 2, little) <= size - 8) return true
        } else if (group == 8L && element in listOf(5L, 22L, 24L) && number(4, 4, little) <= size - 8) return true
    }
    return false
}
/** An ISO file whose `ftyp` box names an HEVC still-image brand (AVIF names none). */
private fun heicSignature(bytes: ByteArray): Boolean {
    if (!bytes.starts("ftyp", 4)) return false
    val box = (0..3).fold(0L) { size, i -> (size shl 8) or (bytes[i].toLong() and 255) }
    val end = minOf(bytes.size.toLong(), box)
    // The major brand, then (past the 4-byte minor version) the compatible brands.
    return (8..end - 4 step 4).any { i ->
        i != 12L && listOf("heic", "heix", "heim", "heis").any { bytes.starts(it, i.toInt()) }
    }
}
private fun fileSignature(safety: FileSafety, bytes: ByteArray): Boolean {
    if (safety.previewKind == "text") {
        if (bytes.isEmpty() || bytes.any { it == 0.toByte() }) return false
        val decoder = Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT)
        return !decoder.decode(ByteBuffer.wrap(bytes), java.nio.CharBuffer.allocate(bytes.size), bytes.size < FILE_SIGNATURE_BYTES).isError
    }
    if (safety.previewKind == "dicom") return dicomSignature(bytes)
    if (safety.previewKind == "email") {
        if (bytes.any { it == 0.toByte() }) return false
        val text = String(bytes, Charsets.ISO_8859_1).replace("\r\n", "\n")
        val end = text.indexOf("\n\n"); if (end < 0) return false
        var seen = false
        for (line in text.substring(0, end).split('\n')) {
            if (line.startsWith(' ') || line.startsWith('\t')) { if (!seen) return false; continue }
            val colon = line.indexOf(':')
            if (colon < 1 || line.take(colon).any { it.code !in 33..126 }) return false
            seen = true
        }
        return seen
    }
    if (safety.previewKind == "cda") {
        var text = String(bytes, Charsets.ISO_8859_1).removePrefix("\u00ef\u00bb\u00bf").trimStart(' ', '\t', '\r', '\n')
        if (text.startsWith("<?xml ")) {
            val end = text.indexOf("?>"); if (end < 0) return false
            text = text.substring(end + 2).trimStart(' ', '\t', '\r', '\n')
        }
        return Regex("^<(?:[A-Za-z_][A-Za-z0-9_.-]*:)?ClinicalDocument(?=[ \t\r\n/>])").containsMatchIn(text)
    }
    return when (safety.suffix) {
        "png" -> bytes.starts("\u0089PNG\r\n\u001a\n")
        "jpg" -> bytes.starts("\u00ff\u00d8\u00ff")
        "heic" -> heicSignature(bytes)
        "webp" -> bytes.starts("RIFF") && bytes.starts("WEBP", 8)
        "gif" -> bytes.starts("GIF87a") || bytes.starts("GIF89a")
        "bmp" -> bytes.starts("BM")
        "pdf" -> bytes.starts("%PDF-")
        "docx" -> bytes.starts("PK\u0003\u0004")
        "rtf" -> bytes.starts("{\\rtf")
        else -> false
    }
}
fun classifyFile(filename: String, declaredType: String?, head: ByteArray): FileSafety {
    require(head.size <= FILE_SIGNATURE_BYTES) { "file_signature_limit" }
    val safety = fileMetadata(filename, declaredType)
    return if (fileSignature(safety, head)) safety else BINARY_SAFETY
}
private val SAFE_FILE_ID = Regex("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

/** The name becomes a path component (cache, share, SAF title), so only a canonical UUID may be
 *  one: anything else throws rather than reaching a filesystem path. */
fun safeFileName(fileId: String, safety: FileSafety): String {
    require(SAFE_FILE_ID.matches(fileId)) { "safe_file_id" }
    return "${fileId.lowercase(Locale.ROOT)}.${safety.suffix}"
}

/** Whether [safeFileName] made this name, as it does for every file with health data that the app shares. */
internal fun isSafeFileName(name: String): Boolean = SAFE_FILE_ID.matches(name.substringBefore('.'))

enum class GeneratedFileFormat(val mime: String, val suffix: String) {
    ZIP("application/zip", "zip"), ENC("application/octet-stream", "enc"), JSON("application/json", "json"),
    CSV("text/csv", "csv"), MD("text/markdown", "md"), PDF("application/pdf", "pdf")
}
fun generatedFileSafety(format: GeneratedFileFormat): FileSafety = FileSafety(format.mime, format.suffix, "unsupported", "attachment", false)

/** Twin: web classifyBlob and iOS classifyStoredFile; preserve the server's binary refusal. */
fun classifyStoredFile(filename: String, declaredType: String?, head: ByteArray): FileSafety =
    if (declaredType?.substringBefore(';')?.trim()?.lowercase(Locale.ROOT) == "application/octet-stream") BINARY_SAFETY
    else classifyFile(filename, declaredType, head)

/** Bounded prefix read, including API 26 devices without InputStream.readNBytes. */
internal fun readFileSignature(input: java.io.InputStream): ByteArray {
    val head = ByteArray(FILE_SIGNATURE_BYTES)
    var count = 0
    while (count < head.size) {
        val read = input.read(head, count, head.size - count)
        if (read < 0) break
        if (read == 0) {
            val next = input.read()
            if (next < 0) break
            head[count++] = next.toByte()
        } else count += read
    }
    return head.copyOf(count)
}

/** Server photo responses have no original filename; only the closed raster signatures apply. */
internal fun hasRasterSignature(bytes: ByteArray): Boolean {
    val head = bytes.copyOfRange(0, minOf(bytes.size, FILE_SIGNATURE_BYTES))
    return listOf("png", "jpg", "webp", "gif", "bmp").any { classifyFile("photo.$it", null, head).previewKind == "image" }
}
