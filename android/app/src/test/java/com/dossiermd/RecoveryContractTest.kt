package com.dossiermd

import com.dossiermd.data.DeviceOut
import com.dossiermd.data.TwoFAEnableResponse
import com.dossiermd.data.TwoFARecoveryAcknowledgeRequest
import com.dossiermd.data.TwoFAStatus
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

// TWIN: iOS DossierMDTests/RecoveryContractTests.swift.
class RecoveryContractTest {
    private val gson = Gson()

    @Test fun legacy_responses_leave_recovery_state_unknown() {
        val status = gson.fromJson("""{"enabled":true}""", TwoFAStatus::class.java)
        assertNull(status.recovery_acknowledged)
        assertNull(status.recovery_codes_remaining)
        val enabled = gson.fromJson("""{"recovery_codes":["synthetic"]}""", TwoFAEnableResponse::class.java)
        assertNull(enabled.recovery_generation)
        val device = gson.fromJson("""{"id":"test","label":"Test","created_at":"2026-10-16T12:00:00Z","last_seen_at":"2026-10-18T12:00:00Z"}""", DeviceOut::class.java)
        assertNull(device.os_name)
        assertNull(device.browser_name)
    }

    @Test fun new_responses_and_acknowledgement_keep_snake_case_wire_fields() {
        val generation = "00000000-0000-4000-8000-000000000001"
        val enabled = gson.fromJson("""{"recovery_codes":[],"recovery_generation":"$generation"}""", TwoFAEnableResponse::class.java)
        assertEquals(generation, enabled.recovery_generation)
        val status = gson.fromJson("""{"enabled":true,"recovery_acknowledged":false,"recovery_codes_remaining":10}""", TwoFAStatus::class.java)
        assertEquals(false, status.recovery_acknowledged)
        assertEquals(10, status.recovery_codes_remaining)
        val request = gson.toJsonTree(TwoFARecoveryAcknowledgeRequest(generation, true)).asJsonObject
        assertEquals(setOf("recovery_generation", "saved"), request.keySet())
        assertEquals(generation, request["recovery_generation"].asString)
        assertEquals(true, request["saved"].asBoolean)
    }
}
