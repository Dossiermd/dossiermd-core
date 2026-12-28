package com.dossiermd

import com.dossiermd.data.archivePassphraseAccepted
import com.dossiermd.data.archivePassphraseTooShort
import com.dossiermd.data.canonicalPassphrase
import com.dossiermd.data.openProtectedArchive
import com.dossiermd.data.protectArchive
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.security.MessageDigest
import java.util.Base64

/** `data/ArchivePassphrase.kt` on `tests/fixtures/archive_unlock_v1.json`. TWINS: web
 *  `archivePassphrase.test.ts`, iOS `ArchivePassphraseTests.swift`. */
class ArchivePassphraseTest {
    private val fixture: JsonObject = JsonParser.parseString(
        sequenceOf(
            File("../tests/fixtures/archive_unlock_v1.json"),
            File("../../tests/fixtures/archive_unlock_v1.json"),
        ).first { it.exists() }.readText(),
    ).asJsonObject

    @Test
    fun charactersAreCountedAsTheServerCountsThem() {
        fixture["too_short"].asJsonArray.forEach { assertTrue(it.asString, archivePassphraseTooShort(it.asString)) }
        fixture["long_enough"].asJsonArray.forEach { assertFalse(it.asString, archivePassphraseTooShort(it.asString)) }
        assertFalse(archivePassphraseTooShort(""))
    }

    @Test
    fun aPassphraseIsAcceptedAndReadAsTheServerDoes() {
        for (case in fixture["archives"].asJsonArray.map { it.asJsonObject }) {
            assertTrue(case["name"].asString, archivePassphraseAccepted(case["typed"].asString))
            assertEquals(case["name"].asString, case["key_text"].asString, canonicalPassphrase(case["typed"].asString))
        }
        val smile = "\uD83D\uDE00"
        for (typed in fixture["long_enough"].asJsonArray.map { it.asString } + smile.repeat(256)) {
            assertTrue(typed, archivePassphraseAccepted(typed))
        }
        val refused = fixture["too_short"].asJsonArray.map { it.asString } +
            listOf(smile.repeat(257), "abcd\u0000efgh", "abcd\tefgh", "abcd\nefgh", "abcdefgh\u0378", "abcdefgh\uD800")
        for (typed in refused) assertFalse(typed, archivePassphraseAccepted(typed))
    }

    @get:Rule val tmp = TemporaryFolder()

    private fun hex(key: String) = fixture[key].asString.chunked(2).map { it.toInt(16).toByte() }.toByteArray()
    private val random = { size: Int -> hex(if (size == 16) "salt" else "nonce_prefix") }

    @Test
    fun protectingMakesTheFileTheUnlockPageOpens() {
        val case = fixture["archives"].asJsonArray[0].asJsonObject
        val file = tmp.newFile().apply { writeBytes(Base64.getDecoder().decode(fixture["zip"].asString)) }
        protectArchive(file, case["typed"].asString, random)
        assertEquals(case["wrapped"].asString, Base64.getEncoder().encodeToString(file.readBytes()))
        assertEquals(listOf(file.name), tmp.root.list()!!.toList())
    }

    @Test
    fun framesOfEverySizeMatchTheServer() {
        for (case in fixture["sizes"].asJsonArray.map { it.asJsonObject }) {
            val file = tmp.newFile().apply { writeBytes(ByteArray(case["plain_bytes"].asInt) { (it % 251).toByte() }) }
            protectArchive(file, "", random) { _, _ -> hex("size_key") }
            val digest = MessageDigest.getInstance("SHA-256").digest(file.readBytes()).joinToString("") { "%02x".format(it) }
            assertEquals(case["plain_bytes"].asString, case["wrapped_sha256"].asString, digest)
            openProtectedArchive(file, "any") { _, _ -> hex("size_key") }
            assertArrayEquals(ByteArray(case["plain_bytes"].asInt) { (it % 251).toByte() }, file.readBytes())
        }
    }

    @Test
    fun openingTakesTheRightPassphraseAndAWholeFile() {
        val case = fixture["archives"].asJsonArray[0].asJsonObject
        val wrapped = Base64.getDecoder().decode(case["wrapped"].asString)
        val zip = Base64.getDecoder().decode(fixture["zip"].asString)
        fun opened(bytes: ByteArray, typed: String) = tmp.newFile().apply { writeBytes(bytes) }.also { openProtectedArchive(it, typed) }.readBytes()
        assertArrayEquals(zip, opened(wrapped, case["typed"].asString))
        assertArrayEquals(zip, opened(zip, ""))
        fun refusal(bytes: ByteArray, typed: String) = assertThrows(IllegalArgumentException::class.java) { opened(bytes, typed) }.message
        assertEquals("archive_passphrase_required", refusal(wrapped, ""))
        assertEquals("archive_passphrase_incorrect", refusal(wrapped, "not this one"))
        for (bytes in listOf(wrapped.copyOf(28), wrapped.copyOf(wrapped.size - 1), wrapped + 1)) {
            assertEquals("archive_passphrase_incorrect", refusal(bytes, case["typed"].asString))
        }
    }
}
