package com.dossiermd

import com.dossiermd.data.InboundAddressAction
import com.dossiermd.data.InboundAddressOut
import com.dossiermd.data.InboundProcessorConsent
import com.dossiermd.data.InboxCountsOut
import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

// TWIN: iOS DossierMDTests/InboundConsentContractTests.swift.
class InboundConsentContractTest {
    private val gson = Gson()

    @Test fun `consent request preserves full fingerprint and previous binding`() {
        val request = InboundAddressAction("rotate", InboundProcessorConsent(true, "v1", "e".repeat(64)), "old")
        val json = gson.toJsonTree(request).asJsonObject
        assertEquals("old", json["previous_address_id"].asString)
        assertEquals("e".repeat(64), json["processor_consent"].asJsonObject["fingerprint"].asString)
        assertTrue(json["processor_consent"].asJsonObject["accepted"].asBoolean)
    }

    @Test fun `old server never supplies setup authority`() {
        val state = gson.fromJson("""{"enabled":false,"attachments_scanned":false}""", InboundAddressOut::class.java)
        assertFalse(state.setup_available)
        assertFalse(state.consent_current)
        assertNull(state.processor_policy)
        assertEquals(0, gson.fromJson("{}", InboxCountsOut::class.java).paused)
        assertEquals(1, gson.fromJson("""{"paused":1,"processing":0}""", InboxCountsOut::class.java).paused)
    }
}
