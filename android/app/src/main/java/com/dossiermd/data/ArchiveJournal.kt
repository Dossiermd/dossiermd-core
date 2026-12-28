package com.dossiermd.data

import com.dossiermd.security.VaultCustody
import com.google.gson.GsonBuilder
import com.google.gson.JsonArray
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.channels.WritableByteChannel
import java.util.zip.CRC32

// The words of the signed-in person's own journal, put into an archive on this phone before it is
// saved, and taken out again before an import. The server builds the archive but only ever holds those
// words sealed, so it can't add them and must not be sent them.
// TWIN: web `lib/archiveJournal.ts`, iOS `Data/ArchiveJournal.swift`; the server half is the `stored`
// members in `app/export/portable.py`. All read `tests/fixtures/archive_journal_v1.json`.

/** [unopened] is how many of the person's own entries kept their words sealed; null when the file
 *  could not be changed: too large (ZIP64), from a server that writes it another way, or no room for
 *  the changed copy. */
fun journalWordsNote(unopened: Int?): String? = when (unopened) {
    null -> "The words of your journal could not be added to this file."
    0 -> null
    1 -> "The words of 1 journal entry could not be opened on this device, so they are not in this file."
    else -> "The words of $unopened journal entries could not be opened on this device, so they are not in this file."
}

/** The journal and cycle days the server had to leave out of an archive, because their stored entry
 *  is damaged: the count in its [UNREADABLE_DAYS_HEADER]. */
fun leftOutDaysNote(count: Int?): String? = when (count) {
    null, 0 -> null
    1 -> "1 damaged journal or cycle day could not be opened, so it is not in this file. The README in the file says which day."
    else -> "$count damaged journal or cycle days could not be opened, so they are not in this file. The README in the file lists them."
}

const val UNREADABLE_DAYS_HEADER = "X-Archive-Unreadable-Days"

private const val JOURNAL_DATA = "data/journal_entries.json"
private val JOURNAL_SHARD = Regex("viewer/data/journal_entries-\\d+\\.js")
private const val END = 22
private const val ZIP64 = 0xffffffffL

/** A member of the ZIP: [at] is its place in the directory; [start] is set for the journal's only. */
private class Member(val name: String, val at: Int, val offset: Long, val size: Long, val start: Long?)

private class Directory(val members: List<Member>, val bytes: ByteBuffer, val end: ByteBuffer, val offset: Long)

private fun ByteBuffer.u16(at: Int) = getShort(at).toInt() and 0xffff
private fun ByteBuffer.u32(at: Int) = getInt(at).toLong() and ZIP64

private fun RandomAccessFile.read(from: Long, to: Long): ByteBuffer {
    check(from in 0..to && to <= length() && to - from <= Int.MAX_VALUE)
    val bytes = ByteArray((to - from).toInt())
    seek(from)
    readFully(bytes)
    return ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
}

/** Every member of the ZIP from its central directory, in file order. */
private fun readDirectory(zip: RandomAccessFile): Directory {
    val end = zip.read(zip.length() - END, zip.length())
    val (count, size, offset) = Triple(end.u16(10), end.u32(12), end.u32(16))
    // The end record sits right behind the directory: no comment, and no ZIP64 records between them.
    check(end.u32(0) == 0x06054b50L && offset + size + END == zip.length() && count != 0xffff)
    val directory = zip.read(offset, offset + size)
    val members = mutableListOf<Member>()
    var at = 0
    while (at < directory.limit()) {
        check(at + 46 <= directory.limit() && directory.u32(at) == 0x02014b50L)
        val nameLength = directory.u16(at + 28)
        val next = at + 46 + nameLength + directory.u16(at + 30) + directory.u16(at + 32)
        check(next <= directory.limit())
        val name = String(directory.array(), at + 46, nameLength, Charsets.UTF_8)
        val local = directory.u32(at + 42)
        val memberSize = directory.u32(at + 24)
        check(local < offset)
        var start: Long? = null
        if (name == JOURNAL_DATA || JOURNAL_SHARD.matches(name)) {
            // Stored, not encrypted, its sizes in the header.
            check(directory.u16(at + 8) == 0 && directory.u16(at + 10) == 0)
            val header = zip.read(local, local + 30)
            check(header.u32(0) == 0x04034b50L)
            start = local + 30 + header.u16(26) + header.u16(28)
            check(start + memberSize <= offset)
        }
        members += Member(name, at, local, memberSize, start)
        at = next
    }
    check(members.size == count)
    return Directory(members.sortedBy { it.offset }, directory, end, offset)
}

/** JSON in plain ASCII with no `<`, so a browser reads it the same inside a script file. */
private fun asciiJson(value: JsonElement, pretty: Boolean = false): String {
    val gson = GsonBuilder().serializeNulls().disableHtmlEscaping()
    val json = (if (pretty) gson.setPrettyPrinting() else gson).create().toJson(value)
    return buildString(json.length) {
        for (c in json) if (c == '<' || c.code >= 0x7f) append("\\u%04x".format(java.util.Locale.ROOT, c.code)) else append(c)
    }
}

private fun JsonObject.text(key: String): String = get(key)?.takeUnless { it.isJsonNull }?.asString.orEmpty()

private fun ownSealed(row: JsonObject, userId: String) = row.text("text").isEmpty() &&
    row.text("encrypted_text").isNotEmpty() && row.text("author_user_id").equals(userId, ignoreCase = true)

private fun RandomAccessFile.copy(from: Long, to: Long, out: WritableByteChannel) {
    var at = from
    while (at < to) at += channel.transferTo(at, to - at, out).also { check(it > 0) }
}

/** Whether [e] is a file this can't change, not a fault to report. The last is a phone without room
 *  for the second copy: the file itself is still whole. */
private fun unchangeable(e: Exception) =
    e is IllegalStateException || e is com.google.gson.JsonParseException || e is java.io.IOException

/** Puts the person's own journal words in the archive in [file]. Other people's entries stay as they
 *  are. Returns what [journalWordsNote] takes. */
fun addJournalWords(file: File, familyId: String, userId: String): Int? {
    var unopened = 0
    try {
        rewriteJournal(file) { row ->
            if (!ownSealed(row, userId)) return@rewriteJournal null
            val (id, day, sealed) = listOf("id", "entry_date", "encrypted_text").map(row::text)
            val text = VaultCustody.decryptJournalText(userId, day, sealed, familyId = familyId, entryId = id)
            if (text == null) unopened++
            text
        }
        return unopened
    } catch (e: Exception) {
        if (!unchangeable(e)) throw e
        return null
    }
}

/** For an archive that another program zipped again: its words would reach the server. */
const val ARCHIVE_WORDS_STAY =
    "DossierMD can’t take the words of your journal out of this file before the upload, " +
        "so nothing was imported. " +
        "Import the archive exactly as you downloaded it."

/** Makes [file] what an import sends: the plain archive without the words of sealed entries. The
 *  server keeps the sealed text and must not see the words, so a protected archive is opened here
 *  too, and a file this can't change is refused. */
fun archiveForImport(file: File, passphrase: String) {
    openProtectedArchive(file, passphrase)
    try {
        rewriteJournal(file) { row -> if (row.text("text").isNotEmpty() && row.text("encrypted_text").isNotEmpty()) "" else null }
    } catch (e: Exception) {
        // No room for the changed copy: that file still holds the words.
        if (e is java.io.IOException || !unchangeable(e)) throw e
        throw IllegalStateException(ARCHIVE_WORDS_STAY)
    }
}

/** Changes the `text` of each journal row that [textOf] answers for to its answer, in
 *  `data/journal_entries.json` and the offline viewer's copy of it, in [file] itself. */
private fun rewriteJournal(file: File, textOf: (JsonObject) -> String?) {
    val changed = File("${file.path}.words")
    try {
        RandomAccessFile(file, "r").use { zip -> writeChanged(zip, changed, textOf) }
        if (changed.exists() && !changed.renameTo(file)) throw java.io.IOException("Could not save download")
    } finally {
        changed.delete()
    }
}

private fun writeChanged(zip: RandomAccessFile, changed: File, textOf: (JsonObject) -> String?) {
    val directory = readDirectory(zip)
    fun read(member: Member): String {
        val start = checkNotNull(member.start)
        return String(zip.read(start, start + member.size).array(), Charsets.UTF_8)
    }
    val data = checkNotNull(directory.members.find { it.name == JOURNAL_DATA })
    val rows = JsonParser.parseString(read(data)).asJsonArray
    val texts = mutableMapOf<String, String>()
    for (row in rows.map { it.asJsonObject }) textOf(row)?.let { texts[row.text("id")] = it }
    if (texts.isEmpty()) return
    fun change(list: JsonArray) = list.map { it.asJsonObject }.forEach { row ->
        texts[row.text("id")]?.let { row.addProperty("text", it) }
    }
    change(rows)

    changed.outputStream().use { stream ->
        val out = stream.channel
        var shift = 0L
        directory.members.forEachIndexed { index, member ->
            check(member.offset + shift < ZIP64)
            directory.bytes.putInt(member.at + 42, (member.offset + shift).toInt())
            val next = directory.members.getOrNull(index + 1)?.offset ?: directory.offset
            if (member.start == null) {
                zip.copy(member.offset, next, out)
                return@forEachIndexed
            }
            check(member.start + member.size == next)
            val text = if (member === data) {
                asciiJson(rows, pretty = true)
            } else {
                // `_statement` in app/export/viewer.py: a call around the JSON, with "<!--" escaped as
                // no JSON reader accepts.
                val shard = read(member)
                val from = shard.indexOf("{\"rows\":")
                check(from > 0 && shard.endsWith("]);"))
                val part = JsonParser.parseString(shard.substring(from, shard.length - 3).replace("<\\!--", "<!--")).asJsonObject
                change(part.getAsJsonArray("rows"))
                "${shard.substring(0, from)}${asciiJson(part)}]);"
            }
            val bytes = text.toByteArray(Charsets.UTF_8)
            val header = zip.read(member.offset, member.start)
            val crc = CRC32().apply { update(bytes) }.value.toInt()
            for ((target, at) in listOf(header to 14, directory.bytes to member.at + 16)) {
                target.putInt(at, crc)
                target.putInt(at + 4, bytes.size)
                target.putInt(at + 8, bytes.size)
            }
            stream.write(header.array())
            stream.write(bytes)
            shift += bytes.size - member.size
        }
        check(directory.offset + shift < ZIP64)
        directory.end.putInt(16, (directory.offset + shift).toInt())
        stream.write(directory.bytes.array())
        stream.write(directory.end.array())
    }
}
