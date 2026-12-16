package com.dossiermd

import com.dossiermd.security.KeyCommitment
import com.dossiermd.security.TnoCrypto
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * `security/KeyCommitment.kt` against EVERY vector of `tests/fixtures/key_commitments_v1.json`.
 * TWINS: `app/security/key_commitment.py` (`tests/test_key_commitment.py`) ↔ web
 * `keyCommitment.test.ts` ↔ iOS `KeyCommitmentTests.swift`.
 */
class KeyCommitmentTest {
    private val raw: JsonObject by lazy {
        val file = sequenceOf(
            File("../tests/fixtures/key_commitments_v1.json"),
            File("../../tests/fixtures/key_commitments_v1.json"),
        ).first { it.exists() }
        JsonParser.parseString(file.readText()).asJsonObject
    }

    private fun hex(s: String) = TnoCrypto.hexToBytes(s)

    @Test
    fun every_fixture_vector_matches_for_both_slots() {
        assertEquals(1, raw.get("version").asInt)
        val vectors = raw.getAsJsonArray("vectors")
        assertTrue("fixture has no vectors", vectors.size() > 0)
        for (el in vectors) {
            val v = el.asJsonObject
            val fid = v.get("family_id").asString
            val epoch = v.get("epoch").asInt
            assertEquals(
                "kc_std $fid@$epoch",
                v.get("kc_std").asString,
                TnoCrypto.bytesToHex(KeyCommitment.commitStandard(hex(v.get("dk_standard").asString), fid, epoch)),
            )
            assertEquals(
                "kc_priv $fid@$epoch",
                v.get("kc_priv").asString,
                TnoCrypto.bytesToHex(KeyCommitment.commitPrivate(hex(v.get("dk_private").asString), fid, epoch)),
            )
        }
    }

    @Test
    fun slots_epochs_and_families_are_separated() {
        val dk = ByteArray(32) { it.toByte() }
        val fid = "6f1c2a3e-8b4d-4c5e-9f60-7a8b9c0d1e2f"
        val std = KeyCommitment.commitStandard(dk, fid, 1)
        assertEquals(KeyCommitment.COMMITMENT_LEN, std.size)
        assertFalse(std.contentEquals(KeyCommitment.commitPrivate(dk, fid, 1)))
        assertFalse(std.contentEquals(KeyCommitment.commitStandard(dk, fid, 2)))
        assertFalse(std.contentEquals(KeyCommitment.commitStandard(dk, "00000000-0000-4000-8000-000000000001", 1)))
        // Case and surrounding space of the id do not change the bytes.
        assertTrue(std.contentEquals(KeyCommitment.commitStandard(dk, " ${fid.uppercase()} ", 1)))
    }

    @Test
    fun refuses_bad_keys_epochs_and_ids() {
        val dk = ByteArray(32)
        val fid = "6f1c2a3e-8b4d-4c5e-9f60-7a8b9c0d1e2f"
        assertThrows(IllegalArgumentException::class.java) { KeyCommitment.commitStandard(ByteArray(31), fid, 1) }
        assertThrows(IllegalArgumentException::class.java) { KeyCommitment.commitPrivate(ByteArray(33), fid, 1) }
        assertThrows(IllegalArgumentException::class.java) { KeyCommitment.commitStandard(dk, fid, 0) }
        assertThrows(IllegalArgumentException::class.java) { KeyCommitment.commitStandard(dk, fid, 0x10000) }
        assertThrows(IllegalArgumentException::class.java) { KeyCommitment.commitStandard(dk, "1-2-3-4-5", 1) }
        assertThrows(IllegalArgumentException::class.java) { KeyCommitment.commitStandard(dk, "not-a-uuid", 1) }
    }
}
