package com.dossiermd

import com.dossiermd.data.archivePassphraseAccepted
import com.dossiermd.data.archivePassphraseHeader
import com.dossiermd.data.archivePassphraseTooShort
import com.dossiermd.data.canonicalPassphrase
import com.dossiermd.data.protectArchive
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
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
    fun everyPassphraseBecomesAHeaderValue() {
        val archives = fixture["archives"].asJsonArray.map { it.asJsonObject }
        assertTrue(archives.isNotEmpty())
        for (case in archives) {
            val sent = archivePassphraseHeader(case["typed"].asString)
            assertEquals(case["name"].asString, case["header"].asString, sent)
            // OkHttp refuses a value a header can't carry.
            okhttp3.Headers.headersOf("X-Archive-Passphrase", sent)
        }
    }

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
        }
    }
}
