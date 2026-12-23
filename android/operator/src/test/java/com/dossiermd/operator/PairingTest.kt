package com.dossiermd.operator

import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PairingTest {
    private val valid = JsonParser.parseString(
        javaClass.getResource("/operator_pairing_v1.json")!!.readText(),
    ).asJsonObject["valid"].asJsonArray.map { it.asJsonObject }

    @Test fun readsWhatTheConsoleShows() {
        check(valid.isNotEmpty())
        for (case in valid) assertEquals(
            Pairing(case["origin"].asString, case["email"].asString, case["code"].asString),
            parsePairing(case["value"].asString),
        )
    }

    @Test fun refusesEverythingElse() {
        val good = valid[0]["value"].asString
        for (bad in listOf(
            "", "https://admin.example.com", good.replace("v=1", "v=2"), good.dropLast(1), "$good&more=1",
            good.replace("dossiermd-operator", "dossiermd"), good.replace("https%3A", "http%3A"),
            // The address shown to the operator must be the one the password goes to.
            good.replace("admin.example.com", "admin.example.com%40evil.example"),
            good.replace("admin.example.com%3A7402", "admin.example.com%2Fpath"),
            good.replace("admin.example.com", "ADMIN.example.com"), good.replace("%3A7402", "%ZZ"),
        )) assertNull(bad, parsePairing(bad))
    }

    @Test fun anAddressIsReducedToItsOriginOrRefused() {
        assertEquals("https://admin.example.com", consoleOrigin(" admin.example.com ", false))
        assertEquals("https://admin.example.com", consoleOrigin("https://Admin.example.com:443/", false))
        assertEquals("https://10.0.0.5:7402", consoleOrigin("10.0.0.5:7402", false))
        assertEquals("http://localhost:7402", consoleOrigin("http://localhost:7402", true))
        for (bad in listOf(
            "", "http://admin.example.com", "http://localhost:7402", "https://a@admin.example.com",
            "https://admin.example.com/console", "https://admin.example.com?x=1", "https://admin.example.com#x",
            "ftp://admin.example.com",
        )) assertNull(bad, consoleOrigin(bad, false))
    }
}
