package com.dossiermd.ui

import com.dossiermd.security.ServerKeyPromptReason
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.File

/**
 * `ui/OutwardSharing.kt` against the `copy` block of `tests/fixtures/outward_sharing_v1.json`,
 * byte for byte (ADR-0061). TWINS: web `outwardSharing.test.ts` ↔ iOS
 * `OutwardSharingTests.swift`.
 */
class OutwardSharingTest {
    private val copy: JsonObject by lazy {
        val file = sequenceOf(
            File("../tests/fixtures/outward_sharing_v1.json"),
            File("../../tests/fixtures/outward_sharing_v1.json"),
        ).first { it.exists() }
        JsonParser.parseString(file.readText()).asJsonObject.getAsJsonObject("copy")
    }

    @Test
    fun every_copy_string_matches_the_fixture() {
        val keys = copy.keySet() - "server_key_prompt"
        assertEquals(keys, OutwardSharingCopy.ALL.keys)
        for (k in keys) assertEquals(k, copy.get(k).asString, OutwardSharingCopy.ALL.getValue(k))
    }

    @Test
    fun the_server_key_prompt_matches_the_fixture() {
        val p = copy.getAsJsonObject("server_key_prompt")
        assertEquals(setOf("title", "first_use", "recovery_key_added"), p.keySet())
        assertEquals(p.get("title").asString, ServerKeyPromptCopy.TITLE)
        assertEquals(p.get("first_use").asString, ServerKeyPromptCopy.FIRST_USE)
        assertEquals(p.get("recovery_key_added").asString, ServerKeyPromptCopy.RECOVERY_KEY_ADDED)
        assertEquals(
            p.get("recovery_key_added").asString.replace("{origin}", "https://dm.example"),
            ServerKeyPromptCopy.body(ServerKeyPromptReason.RECOVERY_KEY_ADDED, "https://dm.example"),
        )
        assertEquals(
            p.get("first_use").asString.replace("{origin}", "https://dm.example"),
            ServerKeyPromptCopy.body(ServerKeyPromptReason.FIRST_USE, "https://dm.example"),
        )
    }

    @Test
    fun the_owner_emergency_line_is_none_stale_or_as_of() {
        val day = 24L * 60 * 60 * 1000
        val fmt = { ms: Long -> "D$ms" }
        val now = 100 * day
        assertEquals(OutwardSharingCopy.EMERGENCY_NONE_OWNER, OutwardSharingCopy.ownerEmergencyLine(null, now, fmt, fmt))
        assertEquals("Your emergency copy was last updated D${now - 8 * day}.", OutwardSharingCopy.ownerEmergencyLine(now - 8 * day, now, fmt, fmt))
        assertEquals("As of D${now - day}", OutwardSharingCopy.ownerEmergencyLine(now - day, now, fmt, fmt))
    }

    @Test
    fun the_safety_code_and_review_lines_fill_their_placeholders() {
        assertEquals(copy.get("SAFETY_CODE_CONTACT_HINT").asString.replace("{family}", "The Lees"),
            OutwardSharingCopy.safetyCodeContactHint("The Lees"))
        assertEquals(copy.get("EMERGENCY_REVIEW_REQUIRED").asString.replace("{person}", "Alex"),
            OutwardSharingCopy.emergencyReviewRequired("Alex"))
    }

    @Test
    fun schedule_status_lines() {
        assertEquals(
            "Your scheduled report to dr@example.com wasn't sent. Open DossierMD on a signed-in device to prepare it.",
            OutwardSharingCopy.scheduleStatusLine("not_prepared", "dr@example.com"),
        )
        assertEquals(OutwardSharingCopy.RESEAL_REQUIRED, OutwardSharingCopy.scheduleStatusLine("reseal_required", "x"))
        assertEquals(
            "Your scheduled report to x was skipped because no device prepared it in time.",
            OutwardSharingCopy.scheduleStatusLine("skipped_not_prepared", "x"),
        )
        assertNull(OutwardSharingCopy.scheduleStatusLine("sent", "x"))
    }

    @Test
    fun a_saved_grant_whose_copy_fails_says_not_prepared_never_success() = kotlinx.coroutines.runBlocking {
        assertNull(emergencyCopyNotice {})
        assertEquals(
            OutwardSharingCopy.EMERGENCY_COPY_NOT_PREPARED,
            emergencyCopyNotice { throw java.io.IOException("lost") },
        )
        // A stale epoch on the snapshot prepare is the same truthful result.
        assertEquals(
            OutwardSharingCopy.EMERGENCY_COPY_NOT_PREPARED,
            emergencyCopyNotice { throw com.dossiermd.data.OutwardShares.EmergencyReviewRequiredException("stale_epoch") },
        )
        // A settings mismatch and a cancellation keep their own handling.
        try {
            emergencyCopyNotice { throw com.dossiermd.data.OutwardShares.EmergencySettingsMismatchException() }
            org.junit.Assert.fail()
        } catch (_: com.dossiermd.data.OutwardShares.EmergencySettingsMismatchException) {}
        try {
            emergencyCopyNotice { throw kotlinx.coroutines.CancellationException("gone") }
            org.junit.Assert.fail()
        } catch (_: kotlinx.coroutines.CancellationException) {}
    }

    private fun req(id: String, status: String, emergency: com.dossiermd.data.EmergencyReleaseOut? = null) =
        com.dossiermd.data.BreakGlassRequestOut(
            id = id, grant_id = "g", member_id = "m-$id", status = status, veto_deadline = "2026-12-06T00:00:00Z",
            created_at = "2026-12-05T00:00:00Z", emergency = emergency,
        )

    @Test
    fun a_released_copy_survives_a_later_read_that_no_longer_carries_it() {
        val kept = mutableMapOf<String, com.dossiermd.data.BreakGlassRequestOut>()
        val sealed = com.dossiermd.data.EmergencyReleaseOut("r1", "fam", 2, "AA", "BB")
        val other = com.dossiermd.data.EmergencyReleaseOut("r2", "fam", 2, "CC", "DD")
        // Only the releasing read carries the sealed blocks.
        keepReleases(kept, listOf(req("r1", "released", emergency = sealed), req("r2", "released", emergency = other)))
        // The next poll sends neither: both are filled back in from memory.
        val later = keepReleases(kept, listOf(req("r1", "released"), req("r2", "released"), req("r3", "pending")))
        assertEquals(sealed, later[0].emergency)
        assertEquals(other, later[1].emergency)
        assertNull(later[2].emergency)
        // A request no longer released drops its kept copy.
        val after = keepReleases(kept, listOf(req("r1", "cancelled"), req("r2", "released")))
        assertNull(after[0].emergency)
        assertEquals(setOf("r2"), kept.keys)
    }
}
