package com.dossiermd.data

import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

// TWIN: iOS OwnerAdmissionModelsTests.swift. Proof fields are optional for installed clients.
class OwnerAdmissionModelsTest {
    private val gson = Gson()

    @Test fun legacyLoginOmitsOwnerProof() {
        val body = gson.toJsonTree(LoginRequest("owner@example.com", "password")).asJsonObject
        assertFalse(body.has("preauth_nonce"))
        assertFalse(body.has("attempt_grant"))
        val old = gson.fromJson("""{"email":"owner@example.com","password":"password"}""", LoginRequest::class.java)
        assertNull(old.attempt_grant)
    }

    @Test fun ownerLoginAndResetEvidenceHaveSeparateFields() {
        val body = gson.toJsonTree(LoginRequest("owner@example.com", "password", preauth_nonce = "nonce", attempt_grant = "grant")).asJsonObject
        assertEquals("nonce", body["preauth_nonce"].asString)
        assertEquals("grant", body["attempt_grant"].asString)
        val reset = gson.toJsonTree(RequestResetRequest("owner@example.com", prior_signin_code = "code")).asJsonObject
        assertEquals("code", reset["prior_signin_code"].asString)
        assertFalse(reset.has("attempt_grant"))
        assertFalse(reset.has("prior_mail_token"))
    }

    @Test fun grantResponseNeverContainsSessionTokens() {
        val grant = gson.fromJson("""{"attempt_grant":"grant","expires_in":300}""", AttemptGrantOut::class.java)
        assertEquals(300, grant.expires_in)
        assertEquals(setOf("attempt_grant", "expires_in"), gson.toJsonTree(grant).asJsonObject.keySet())
    }

    @Test fun patCustomEncoderRetainsOwnerProofAndNullExpiry() {
        val old = gson.toJsonTree(ApiTokenCreate("test", "password", expires_in = null)).asJsonObject
        assertTrue(old["expires_in"].isJsonNull)
        assertFalse(old.has("preauth_nonce"))
        assertFalse(old.has("attempt_grant"))
        val proof = gson.toJsonTree(ApiTokenCreate("test", "password", preauth_nonce = "nonce", attempt_grant = "grant")).asJsonObject
        assertEquals("nonce", proof["preauth_nonce"].asString)
        assertEquals("grant", proof["attempt_grant"].asString)
    }
}
