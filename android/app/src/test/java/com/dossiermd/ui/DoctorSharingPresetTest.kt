package com.dossiermd.ui

import com.google.gson.JsonParser
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The doctor-sharing presets and copy. TWIN: iOS DoctorSharingPresetTests.swift (same
 * vectors) ↔ web lib/doctorSharing.ts; copy pinned by tests/fixtures/doctor_sharing_v1.json.
 */
class DoctorSharingPresetTest {
    @Test fun theDocumentPresetPreservesItsExactScope() {
        val documents = documentDoctorSharingPreset("mem-1", setOf("condition-b", "condition-a"))
        assertEquals(DoctorSharingPreset("mem-1", listOf("documents"),
            listOf("condition-a", "condition-b"), null), documents)
    }

    @Test fun anUnfilteredDocumentShareIsStillDocumentsOnly() {
        assertEquals(DoctorSharingPreset("mem-1", listOf("documents"), emptyList(), null),
            documentDoctorSharingPreset("mem-1", emptySet()))
    }

    @Test fun copyAndAccessKindsMatchTheFixture() {
        val fixture = JsonParser.parseString(
            requireNotNull(javaClass.classLoader?.getResource("doctor_sharing_v1.json")).readText(),
        ).asJsonObject
        val copy = fixture.getAsJsonObject("copy")
        val declared = DoctorSharingCopy::class.java.declaredFields
            .filter { java.lang.reflect.Modifier.isStatic(it.modifiers) && it.type == String::class.java }
            .associate { it.name to it.get(null) as String }
        assertEquals(copy.keySet(), declared.keys)
        for (key in copy.keySet()) assertEquals(key, copy[key].asString, declared.getValue(key))
        val kinds = fixture.getAsJsonArray("access_kinds").map { it.asJsonObject }
            .map { AccessKind(it["key"].asString, it["label"].asString, it["copy"].asString) }
        assertEquals(kinds, ACCESS_KINDS)
    }
    private fun http(status: Int, json: Boolean = true): retrofit2.HttpException {
        val type = (if (json) "application/json" else "text/html").toMediaType()
        val body = if (json) """{"detail":"x"}""" else "<html>gateway</html>"
        return retrofit2.HttpException(retrofit2.Response.error<Any>(status, body.toResponseBody(type)))
    }

    /** Review: the mint has no Idempotency-Key replay, so an answer that may have minted
     *  latches the final action off (a second tap would mint a second link). TWIN: iOS DoctorSharingPresetTests.testUnconfirmedMintLatchesTheFinalAction. */
    @Test fun anUnconfirmedMintLatchesTheFinalAction() {
        assertTrue(mintOutcomeUnconfirmed(java.io.IOException("lost")))
        assertTrue(mintOutcomeUnconfirmed(http(502)))
        assertTrue(mintOutcomeUnconfirmed(http(500)))
        assertTrue(mintOutcomeUnconfirmed(http(403, json = false))) // an appliance, not DossierMD
        assertFalse(mintOutcomeUnconfirmed(http(422)))
        assertFalse(mintOutcomeUnconfirmed(http(409)))
        // A cancelled or failed sharing step-up sent nothing — never latched.
        assertFalse(mintOutcomeUnconfirmed(LocalWriteRefusal("Sharing cancelled.")))
        val ready = { unconfirmed: Boolean, delivery: DoctorDelivery ->
            doctorFinalEnabled(finishable = true, delivery = delivery, busy = false, retryReady = true,
                created = false, canRetry = true, mintUnconfirmed = unconfirmed)
        }
        assertTrue(ready(false, DoctorDelivery.LINK))
        assertFalse(ready(true, DoctorDelivery.LINK))
        assertFalse(ready(false, DoctorDelivery.PRINT))
        // Still held while the native renderer is incomplete.
        assertFalse(doctorFinalEnabled(NATIVE_RENDERER_COMPLETE, DoctorDelivery.LINK, false, true, false, true, false))
    }
}
