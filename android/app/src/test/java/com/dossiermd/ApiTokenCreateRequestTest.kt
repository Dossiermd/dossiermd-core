package com.dossiermd

import com.dossiermd.data.ApiTokenCreate
import com.dossiermd.data.ApiService
import com.dossiermd.data.UnitUpdate
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Wire twin: iOS ApiKeysCreateTests.swift. Expiry choices follow ApiTokenCreate in OpenAPI. */
class ApiTokenCreateRequestTest {
    private fun body(request: ApiTokenCreate) = JsonParser.parseString(Gson().toJson(request)).asJsonObject

    @Test fun neverIsExplicitNullWithoutChangingOtherOptionalFields() {
        val json = body(ApiTokenCreate("Dashboard", " password ", expires_in = null))
        assertTrue(json.has("expires_in"))
        assertTrue(json["expires_in"].isJsonNull)
        assertEquals(" password ", json["current_password"].asString)
        assertFalse(json.has("totp_code"))
        assertFalse(json.has("family_id"))
        assertFalse(JsonParser.parseString(Gson().toJson(UnitUpdate())).asJsonObject.has("name"))
    }

    @Test fun finiteChoiceKeepsTheContractDuration() {
        assertEquals("30d", body(ApiTokenCreate("Dashboard", "password", expires_in = "30d"))["expires_in"].asString)
    }

    @Test fun defaultIsNinetyDays() {
        assertEquals("90d", body(ApiTokenCreate("Dashboard", "password"))["expires_in"].asString)
    }

    @Test fun bulkRevocationUsesTheResolvedContractRoute() {
        val method = ApiService::class.java.methods.firstOrNull { it.name == "revokeAllApiTokens" }
        org.junit.Assert.assertNotNull("The native client must expose DELETE /me/api-tokens", method)
        assertEquals("me/api-tokens", requireNotNull(method).getAnnotation(retrofit2.http.DELETE::class.java).value)
        assertEquals(1, method.parameterCount) // Suspend continuation only; no token id or body.
    }
}
