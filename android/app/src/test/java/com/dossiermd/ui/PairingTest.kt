package com.dossiermd.ui

import com.google.gson.JsonParser
import org.junit.Assert.*
import org.junit.Test

// Twins: web/src/lib/pairing.test.ts ↔ iOS DossierMDTests/PairingTests.swift.
class PairingTest {
    @Test fun sharedConformance() {
        val fixture = JsonParser.parseReader(javaClass.getResourceAsStream("/connection_codes_v1.json")!!.reader()).asJsonObject
        for (vector in fixture["vectors"].asJsonArray) {
            val v = vector.asJsonObject
            val expected = v["expected"].let { if (it.isJsonNull) null else it.asString }
            assertEquals(v["name"].asString, expected, parsePairingCode(v["input"].asString))
        }
        assertEquals(fixture["qr"].asString, pairingQrValue(fixture["canonical"].asString))
        assertEquals(fixture["copy"].asJsonObject.entrySet().associate { it.key to it.value.asString }, CONNECTION_COPY)
    }
}
