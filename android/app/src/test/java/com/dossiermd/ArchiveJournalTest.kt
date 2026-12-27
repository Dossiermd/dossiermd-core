package com.dossiermd

import com.dossiermd.data.ARCHIVE_WORDS_STAY
import com.dossiermd.data.addJournalWords
import com.dossiermd.data.archiveForImport
import com.dossiermd.data.journalWordsNote
import com.dossiermd.data.protectArchive
import com.dossiermd.security.VaultCustody
import com.google.gson.JsonArray
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Base64
import java.util.zip.ZipFile
import java.util.zip.ZipInputStream

/** `data/ArchiveJournal.kt` on `tests/fixtures/archive_journal_v1.json`. TWINS: web
 *  `archiveJournal.test.ts`, iOS `ArchiveJournalTests.swift`. */
class ArchiveJournalTest {
    private val fixture: JsonObject = JsonParser.parseString(
        sequenceOf(
            File("../tests/fixtures/archive_journal_v1.json"),
            File("../../tests/fixtures/archive_journal_v1.json"),
        ).first { it.exists() }.readText(),
    ).asJsonObject
    private val zip = Base64.getDecoder().decode(fixture["zip"].asString)
    private val familyId = fixture["family_id"].asString
    private val userId = fixture["user_id"].asString
    private val words = fixture["words"].asJsonObject
    private val data = "data/journal_entries.json"
    private val shards = listOf("viewer/data/journal_entries-000.js", "viewer/data/journal_entries-001.js")

    @get:Rule val tmp = TemporaryFolder()

    @Before
    fun holdTheJournalKey() {
        VaultCustody.storeJournalKey(userId, Base64.getDecoder().decode(fixture["vk_journal"].asString))
    }

    @After
    fun forgetIt() = VaultCustody.clearAll()

    private fun file(bytes: ByteArray) = tmp.newFile().apply { writeBytes(bytes) }

    /** Read both ways a ZIP can be: by its directory and from the start. Both check every CRC. */
    private fun members(file: File): Map<String, ByteArray> {
        val listed = ZipFile(file).use { z -> z.entries().asSequence().associate { it.name to z.getInputStream(it).readBytes() } }
        val streamed = ZipInputStream(file.inputStream()).use { z ->
            generateSequence { z.nextEntry }.associate { it.name to z.readBytes() }
        }
        assertEquals(listed.keys, streamed.keys)
        listed.forEach { (name, bytes) -> assertArrayEquals(name, bytes, streamed.getValue(name)) }
        return listed
    }

    private fun rows(shard: ByteArray): JsonArray {
        val script = String(shard)
        val json = script.substring(script.indexOf("{\"rows\":"), script.length - 3).replace("<\\!--", "<!--")
        return JsonParser.parseString(json).asJsonObject.getAsJsonArray("rows")
    }

    @Test
    fun theAuthorsOwnWordsAndNobodyElsesGoInTheDataAndTheViewersCopy() {
        val file = file(zip)
        val before = members(file)
        assertEquals(fixture["unopened"].asInt, addJournalWords(file, familyId, userId.uppercase(), zeroKnowledge = false))
        val after = members(file)
        assertEquals(before.keys.toList(), after.keys.toList())
        val expected = JsonParser.parseString(String(before.getValue(data))).asJsonArray
        for (row in expected.map { it.asJsonObject }) words[row["id"].asString]?.let { row.add("text", it) }
        assertEquals(expected, JsonParser.parseString(String(after.getValue(data))))
        assertEquals(expected, JsonArray().apply { shards.forEach { addAll(rows(after.getValue(it))) } })
        for (name in shards + data) assertTrue(name, after.getValue(name).all { it == '\n'.code.toByte() || it in 0x20..0x7e })
        for (name in shards) assertFalse(name, "<" in String(after.getValue(name)))
        for (name in before.keys - shards.toSet() - data) assertArrayEquals(name, before[name], after[name])
        assertEquals("a file was left behind", listOf(file.name), tmp.root.list()!!.toList())
    }

    @Test
    fun theWordsAreTakenOutAgainBeforeAnImport() {
        val before = members(file(zip))
        for (passphrase in listOf("", "correct horse")) {
            val file = file(zip)
            addJournalWords(file, familyId, userId, zeroKnowledge = false)
            if (passphrase.isNotEmpty()) protectArchive(file, passphrase)
            archiveForImport(file, userId, false, passphrase)
            val sent = members(file)
            assertEquals(JsonParser.parseString(String(before.getValue(data))), JsonParser.parseString(String(sent.getValue(data))))
            for (name in shards) assertEquals(name, rows(before.getValue(name)), rows(sent.getValue(name)))
        }
    }

    @Test
    fun aFileWithNoSuchWordsIsSentAsItIs() {
        assertArrayEquals(zip, file(zip).also { archiveForImport(it, userId, false, "") }.readBytes())
    }

    @Test
    fun aZipAnotherProgramPackedAgainIsRefusedUnlessThisJournalIsNotSealed() {
        val again = java.io.ByteArrayOutputStream().also { out ->
            java.util.zip.ZipOutputStream(out).use { packed ->
                for ((name, bytes) in members(file(zip))) {
                    packed.putNextEntry(java.util.zip.ZipEntry(name))
                    packed.write(bytes)
                }
            }
        }.toByteArray()
        val refused = assertThrows(IllegalStateException::class.java) { archiveForImport(file(again), userId, false, "") }
        assertEquals(ARCHIVE_WORDS_STAY, refused.message)
        VaultCustody.clearAll()
        assertThrows("the key is not open yet", IllegalStateException::class.java) { archiveForImport(file(again), userId, true, "") }
        assertArrayEquals(again, file(again).also { archiveForImport(it, userId, false, "") }.readBytes())
    }

    @Test
    fun withoutTheJournalKeyTheArchiveStaysAsItCame() {
        VaultCustody.clearAll()
        val file = file(zip)
        assertEquals(3, addJournalWords(file, familyId, userId, zeroKnowledge = false))
        assertArrayEquals(zip, file.readBytes())
    }

    @Test
    fun nothingChangesForSomeoneWithNoSealedEntries() {
        val file = file(zip)
        assertEquals(0, addJournalWords(file, familyId, "99999999-9999-4999-8999-999999999999", zeroKnowledge = false))
        assertArrayEquals(zip, file.readBytes())
    }

    @Test
    fun aFileItCannotChangeIsSavedAsItCame() {
        val directory = ByteBuffer.wrap(zip).order(ByteOrder.LITTLE_ENDIAN).getInt(zip.size - 6)
        val text = String(zip, Charsets.ISO_8859_1)
        val journal = text.indexOf(data, directory) - 46
        fun patched(change: (ByteBuffer) -> Unit) = zip.copyOf().also { change(ByteBuffer.wrap(it).order(ByteOrder.LITTLE_ENDIAN)) }
        val files = mapOf(
            "not a ZIP" to "file".toByteArray(),
            "empty" to ByteArray(0),
            "cut short" to zip.copyOf(zip.size - 1),
            "with a comment" to zip + 1,
            "with more members than its end record can count" to patched { it.putShort(zip.size - 12, -1) },
            "with a compressed journal" to patched { it.putShort(journal + 10, 8) },
            "with a journal that runs past the directory" to patched { it.putInt(journal + 24, 0xffff) },
            "with a member beyond the end" to patched { it.putInt(directory + 42, -1) },
            "whose journal is not JSON" to patched { it.put(text.indexOf("[\n"), 'x'.code.toByte()) },
        )
        for ((name, bytes) in files) {
            val file = file(bytes)
            assertNull(name, addJournalWords(file, familyId, userId, zeroKnowledge = false))
            assertArrayEquals(name, bytes, file.readBytes())
        }
    }

    @Test
    fun someoneWhoseWordsTheServerCanReadIsToldNothingAboutAFileItCannotChange() {
        VaultCustody.clearAll()
        assertEquals(0, addJournalWords(file("file".toByteArray()), familyId, userId, zeroKnowledge = false))
    }

    @Test
    fun aPhoneWithoutRoomForTheChangedCopyKeepsTheDownload() {
        val file = file(zip)
        // A folder where the copy would go: it can't be written, as on a full phone.
        File(File("${file.path}.words").apply { mkdir() }, "x").writeText("x")
        assertNull(addJournalWords(file, familyId, userId, zeroKnowledge = false))
        assertArrayEquals(zip, file.readBytes())
    }

    @Test
    fun theNoteSaysPlainlyWhichWordsAreNotInTheFile() {
        assertNull(journalWordsNote(0))
        assertEquals("The words of 1 journal entry could not be opened on this device, so they are not in this file.", journalWordsNote(1))
        assertEquals("The words of 2 journal entries could not be opened on this device, so they are not in this file.", journalWordsNote(2))
        assertEquals("The words of your journal could not be added to this file.", journalWordsNote(null))
    }
}
