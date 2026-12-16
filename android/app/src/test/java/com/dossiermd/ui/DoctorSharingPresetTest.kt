package com.dossiermd.ui

import com.dossiermd.data.HubOut
import com.dossiermd.data.HubWindow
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
    @Test fun documentAndHubPresetsPreserveTheirExactScope() {
        val documents = documentDoctorSharingPreset("mem-1", setOf("condition-b", "condition-a"))
        assertEquals(DoctorSharingPreset("mem-1", listOf("documents"),
            listOf("condition-a", "condition-b"), null, null), documents)
        val hub = HubOut(id = "r:condition-a:0", member_id = "mem-1", title = "Hub-only review",
            default_window = HubWindow(preset = "90d"))
        assertEquals(DoctorSharingPreset("mem-1", emptyList(), emptyList(), null, hub.id),
            hubDoctorSharingPreset(hub, TimeRangeSel(preset = "90d")))
        assertEquals(30, hubDoctorSharingPreset(hub, TimeRangeSel(preset = "30d")).windowDays)
        assertEquals(null, hubDoctorSharingPreset(hub.copy(default_window = HubWindow(preset = "all")),
            TimeRangeSel(preset = "all")).windowDays)
    }

    @Test fun anUnfilteredDocumentShareIsStillDocumentsOnly() {
        assertEquals(DoctorSharingPreset("mem-1", listOf("documents"), emptyList(), null, null),
            documentDoctorSharingPreset("mem-1", emptySet()))
    }

    @Test fun aHubShareOnAnotherWindowThanItsDefaultSendsThatWindow() {
        val hub = HubOut(id = "hub-1", member_id = "mem-2", title = "Asthma",
            default_window = HubWindow(preset = "all"))
        // "All" is the hub's default here, so 90D is an override; never a fresh section default.
        val preset = hubDoctorSharingPreset(hub, TimeRangeSel(preset = "90d"))
        assertEquals(DoctorSharingPreset("mem-2", emptyList(), emptyList(), 90, "hub-1"), preset)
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
     *  latches the final action off (a second tap would mint a second link or send a second
     *  email). TWIN: iOS DoctorSharingPresetTests.testUnconfirmedMintLatchesTheFinalAction. */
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
        assertTrue(ready(false, DoctorDelivery.EMAIL))
        assertFalse(ready(true, DoctorDelivery.LINK))
        assertFalse(ready(true, DoctorDelivery.EMAIL))
        assertFalse(ready(false, DoctorDelivery.PRINT))
        // Still held while the native renderer is incomplete.
        assertFalse(doctorFinalEnabled(NATIVE_RENDERER_COMPLETE, DoctorDelivery.LINK, false, true, false, true, false))
    }

    /** Review nit: the sent address is trimmed by the fixture set, like the validator —
     *  Kotlin `trim()` kept a leading U+FEFF the validator had already ignored. */
    @Test fun theEmailedAddressIsTrimmedByTheRecipientTwin() {
        assertEquals("doctor@example.test", doctorRecipient(DoctorDelivery.EMAIL, "\uFEFF doctor@example.test\u3000"))
        assertEquals(null, doctorRecipient(DoctorDelivery.EMAIL, "\uFEFF \u00A0"))
        assertEquals(null, doctorRecipient(DoctorDelivery.LINK, "doctor@example.test"))
        assertEquals(null, reportRecipientError("\uFEFFdoctor@example.test", required = true))
    }
}
