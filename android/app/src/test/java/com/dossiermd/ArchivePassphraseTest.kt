package com.dossiermd

import com.dossiermd.data.archivePassphraseHeader
import com.dossiermd.data.archivePassphraseTooShort
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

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
}
