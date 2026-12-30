package com.dossiermd.ui

import com.dossiermd.data.offline.OfflinePolicy
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// TWIN vectors: web foregroundAdmission.test.ts ↔ iOS ForegroundAdmissionTests.swift.
class ForegroundAdmissionTest {
    private val now = 1_792_152_000.0

    private fun refusal(status: Int, body: String, mediaType: String = "application/json", retryAfter: String? = null) =
        HttpException(
            Response.error<Any>(
                body.toResponseBody(mediaType.toMediaType()),
                okhttp3.Response.Builder()
                    .code(status)
                    .message("x")
                    .protocol(okhttp3.Protocol.HTTP_1_1)
                    .request(okhttp3.Request.Builder().url("https://example.test/").build())
                    .apply { if (retryAfter != null) header("Retry-After", retryAfter) }
                    .build(),
            ),
        )

    @Test
    fun busy_and_unavailable_stay_distinct_at_the_same_wait() {
        for ((header, duration) in listOf("5" to "5 seconds", "120" to "2 minutes")) {
            val busy = foregroundRetry(503, "parser_busy", header, null, now)!!
            val unavailable = foregroundRetry(503, "parser_unavailable", header, null, now)!!
            assertEquals(ForegroundRetryKind.BUSY, busy.kind)
            assertEquals(ForegroundRetryKind.UNAVAILABLE, unavailable.kind)
            assertEquals(busy.wait, unavailable.wait)
            assertEquals("This is busy. Try again in $duration.", foregroundWaitMessage(busy, "unused"))
            assertEquals("This is temporarily unavailable. Try again in $duration.", foregroundWaitMessage(unavailable, "unused"))
            val remaining = remainingForegroundRetry(unavailable, now + 1)
            assertEquals(ForegroundRetryKind.UNAVAILABLE, remaining.kind)
            assertEquals(unavailable.wait.deadlineEpochSeconds, remaining.wait.deadlineEpochSeconds, 0.0)
        }
    }

    @Test
    fun pins_the_fixed_example_sentences() {
        assertEquals("This is busy. Try again in 1 second.", foregroundWaitMessage(foregroundRetry(503, "kdf_busy", "1", null, now)!!, "x"))
        assertEquals("This is busy. Try again in 2 minutes.", foregroundWaitMessage(foregroundRetry(503, "zip_busy", "120", null, now)!!, "x"))
        // The catalogue typeahead's 2 s statement timeout, Retry-After: 1.
        assertEquals("This is busy. Try again in 1 second.", foregroundWaitMessage(foregroundRetry(503, "catalogue_busy", "1", null, now)!!, "x"))
        assertEquals(
            "This is temporarily unavailable. Try again in 5 seconds.",
            foregroundWaitMessage(foregroundRetry(503, "parser_unavailable", "5", null, now)!!, "x"),
        )
    }

    @Test
    fun fallbacks_apply_only_to_absent_or_malformed_headers() {
        for (header in listOf(null, "", "soon", "-3", "1.5")) {
            assertEquals(1L, foregroundRetry(503, "kdf_busy", header, null, now)!!.wait.retryAfterSeconds)
            assertEquals(5L, foregroundRetry(503, "parser_unavailable", header, null, now)!!.wait.retryAfterSeconds)
        }
        assertEquals(60L, foregroundRetry(503, "kdf_busy", "60", null, now)!!.wait.retryAfterSeconds)
    }

    @Test
    fun long_waits_keep_their_prefix_and_security_store_keeps_its_sentence() {
        val busy = foregroundRetry(503, "kdf_busy", (2 * 86_400).toString(), null, now)!!
        assertEquals("This is busy. Try again after D.", foregroundWaitMessage(busy, "D"))
        val store = foregroundRetry(503, "security_store_unavailable", "99", null, now)!!
        assertEquals(5L, store.wait.retryAfterSeconds)
        assertEquals(SECURITY_STORE_UNAVAILABLE, foregroundWaitMessage(store, "x"))
    }

    @Test
    fun the_restore_gate_keeps_a6s_sentence_and_delay() {
        val gate = foregroundRetry(503, "restore_gate_busy", "7", null, now)!!
        assertEquals(ForegroundRetryKind.BUSY, gate.kind)
        assertEquals(now + 7, gate.wait.deadlineEpochSeconds, 0.0)
        assertEquals(RESTORE_GATE_BUSY_MESSAGE, foregroundWaitMessage(gate, "x"))
        assertEquals(1L, foregroundRetry(503, "restore_gate_busy", "Wed, 21 Oct 2026 07:28:00 GMT", null, now)!!.wait.retryAfterSeconds)
    }

    @Test
    fun nothing_else_is_recognized() {
        assertNull(foregroundRetry(503, "something_else", "5", null, now))
        assertNull(foregroundRetry(503, null, "5", null, now))
        assertNull(foregroundRetry(429, "kdf_busy", "5", null, now))
        assertNull(foregroundRetry(409, "extraction_not_ready", "5", null, now))
    }

    @Test
    fun a_real_json_503_is_typed_and_stays_unreachable_without_ending_the_session() {
        val busy = refusal(503, """{"detail":{"code":"kdf_busy","message":"Busy."}}""", retryAfter = "7")
        val retry = foregroundRetryFromError(busy, now)!!
        assertEquals("kdf_busy", retry.code)
        assertEquals(7L, retry.wait.retryAfterSeconds)
        // The body was only peeked: the generic reader still sees it.
        assertTrue(busy.response()!!.errorBody()!!.string().contains("kdf_busy"))
        assertTrue(OfflinePolicy.isUnreachable(busy))
        assertFalse(OfflinePolicy.isApiRejection(busy))
        // A proxy's HTML 503 is not DossierMD's answer.
        assertNull(foregroundRetryFromError(refusal(503, "<html>busy</html>", "text/html", "7"), now))
        assertNull(foregroundRetryFromError(java.io.IOException("down"), now))
    }

    @Test
    fun the_central_mappers_show_the_wait_not_offline_copy() {
        val body = """{"detail":{"code":"kdf_busy","message":"Busy."}}"""
        assertTrue(friendlyWriteError(refusal(503, body, retryAfter = "1"), "fallback").startsWith("This is busy. Try again in"))
        assertTrue(readFailureMessage(refusal(503, body, retryAfter = "1"), "fallback").startsWith("This is busy. Try again in"))
    }

    @Test
    fun a_foreground_refusal_gates_only_its_own_action_until_the_receipt_deadline() {
        // TWIN: web useAuthRetry ↔ iOS AuthRetryState (Person report link,
        // share-link form and schedule password replacement all hold their wait here).
        var clock = now
        val state = AuthRetryState { clock }
        val busy = refusal(503, """{"detail":{"code":"kdf_busy","message":"Busy."}}""", retryAfter = "7")
        assertTrue(state.record(REPORT_LINK_ACTION, busy))
        assertFalse(state.canRetry(REPORT_LINK_ACTION, now + 6))
        assertEquals("This is busy. Try again in 1 second.", state.message(REPORT_LINK_ACTION, now + 6))
        assertEquals("Create link", state.label(REPORT_LINK_ACTION, "Create link", now + 6))
        assertTrue(state.canRetry(CREATE_LINK_ACTION, now + 6))
        // Expiry only re-enables an explicit retry; nothing is submitted.
        clock = now + 7
        assertTrue(state.canRetry(REPORT_LINK_ACTION, now + 7))
        assertNull(state.message(REPORT_LINK_ACTION, now + 7))
        assertEquals("Retry", state.label(REPORT_LINK_ACTION, "Create link", now + 7))
        // A plain write error is not a wait.
        assertFalse(state.record(CREATE_LINK_ACTION, refusal(400, """{"detail":"bad"}""")))
        assertTrue(state.canRetry(CREATE_LINK_ACTION))
        assertEquals("password:s1", schedulePasswordAction("s1"))
    }

    @Test
    fun a_busy_refusal_stays_typed_before_offline_mapping() {
        val busy = refusal(503, """{"detail":{"code":"kdf_busy","message":"Busy."}}""", retryAfter = "7")
        assertTrue(com.dossiermd.data.isForegroundRefusal(busy))
        assertTrue(com.dossiermd.data.isForegroundRefusal(
            refusal(503, """{"detail":{"code":"security_store_unavailable","message":"x"}}"""),
        ))
        assertFalse(com.dossiermd.data.isForegroundRefusal(refusal(503, """{"detail":{"code":"other"}}""")))
        assertFalse(com.dossiermd.data.isForegroundRefusal(refusal(503, "<html>busy</html>", "text/html")))
    }

    @Test
    fun the_auth_copy_is_unchanged() {
        assertEquals("Too many attempts. Try again in 2 minutes.", authWaitMessage(parseAuthRetry("120", null, now), "x"))
        assertEquals("Try again in 7 seconds.", retryWaitText(parseAuthRetry("7", null, now), "x"))
        assertEquals(60L, parseAuthRetry(null, null, now).retryAfterSeconds)
        assertEquals(1L, parseAuthRetry(null, null, now, 1L).retryAfterSeconds)
    }

    // Twin vectors (web foregroundAdmission.test.ts ↔ iOS ForegroundAdmissionTests.swift).
    @Test
    fun the_kms_busy_refusal_keeps_its_receipt_deadline_and_copy() {
        val retry = foregroundRetry(503, "kms_busy", "120", null, now)!!
        assertEquals(ForegroundRetryKind.BUSY, retry.kind)
        assertEquals("This is busy. Try again in 2 minutes.", foregroundWaitMessage(retry, "unused"))
        assertEquals(retry.wait.deadlineEpochSeconds, remainingForegroundRetry(retry, now + 2).wait.deadlineEpochSeconds, 0.0)
        val seven = foregroundRetry(503, "kms_busy", "7", null, now)!!
        assertEquals("This is busy. Try again in 7 seconds.", foregroundWaitMessage(seven, "unused"))
        assertEquals(
            "This is busy. Try again in 5 seconds.",
            foregroundWaitMessage(remainingForegroundRetry(seven, now + 2), "unused"),
        )
        val malformed = foregroundRetry(503, "kms_busy", "soon", null, now)!!
        assertEquals("This is busy. Try again in 1 second.", foregroundWaitMessage(malformed, "unused"))
        assertNull(foregroundRetry(429, "kms_busy", "7", null, now))
        assertNull(foregroundRetry(503, "kms_unknown", "7", null, now))
        // Still a 503: unreachable for the offline policy, never a session rejection.
        val busy = refusal(503, """{"detail":{"code":"kms_busy","message":"This is busy."}}""", retryAfter = "7")
        assertTrue(com.dossiermd.data.isForegroundRefusal(busy))
    }

    @Test
    fun a_persisted_busy_job_gets_safe_copy_without_a_timer() {
        assertEquals("This is busy. Try again shortly.", foregroundJobMessage("kms_busy"))
        assertNull(foregroundJobMessage("export_failed"))
        assertNull(foregroundJobMessage(null))
    }

    // Twin vectors: web foregroundAdmission.test.ts ↔ iOS ForegroundAdmissionTests.swift.
    @Test
    fun a_failed_jobs_stored_error_is_never_rendered_raw() {
        val vectors =
            listOf(
                "kms_busy" to "This is busy. Try again shortly.",
                "policy_denied" to "This action is no longer available for this family.",
                "zip_busy" to "This is busy. Try again shortly.",
                // An older server stored the sentence: it reads as the same busy copy.
                "Build is busy. Try again shortly." to "This is busy. Try again shortly.",
                "export_authorization_changed" to "Prepare a new archive.",
                "recovery_cancelled" to "Cancelled during a service restore. Try again.",
                "archive_invalid" to "This archive couldn't be read. Export a new archive and try again.",
                "archive_unsupported" to
                    "This isn't an archive this version of DossierMD can import. Check you chose a DossierMD archive.",
                "archive_too_large" to "This archive is too large to import here. Ask your operator to raise the limit.",
                "archive_source_gone" to "The uploaded archive is no longer available. Upload it again.",
                "export_too_large" to "This is too large to prepare in the background. Download it directly, or ask your operator to raise the limit.",
                "backup_too_large" to "This family has more data than one backup can hold. Ask your operator for help.",
                "member_limit_reached" to
                    "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit.",
                "storage_limit_reached" to
                    "This family has reached its storage limit. Free up space or ask your operator to raise the limit.",
                "person_creation_limit" to "You have reached today's limit of 20 new people.",
                // Only the quota refusals an import can raise.
                "user_limit_reached" to "This couldn't be completed. Try again.",
                "Cancelled by recovery." to "This couldn't be completed. Try again.",
                "export_failed" to "This couldn't be completed. Try again.",
                "RuntimeError: Alex's archive member 3 is corrupt" to "This couldn't be completed. Try again.",
                "" to "This couldn't be completed. Try again.",
                null to "This couldn't be completed. Try again.",
            )
        for ((stored, copy) in vectors) assertEquals(stored, copy, exportJobErrorMessage(stored))
    }

    @Test
    fun a_backup_over_the_limit_says_so() {
        val tooLarge = refusal(413, """{"detail":{"code":"backup_too_large","message":"Too much."}}""")
        assertEquals("This family has more data than one backup can hold. Ask your operator for help.", backupFailureMessage(tooLarge))
        assertEquals("Could not build the backup.", backupFailureMessage(refusal(500, "{}")))
        assertEquals("You can export up to 6 times", backupFailureMessage(IllegalStateException("You can export up to 6 times")))
        assertEquals(RECENT_AUTH_ACTION_CANCELLED, backupFailureMessage(RecentAuthCancelled()))
    }

    // TWIN vectors: web useFormWrite.uploadRefusal.test.ts ↔ iOS ForegroundAdmissionTests.swift.
    @Test
    fun an_upload_refused_by_the_parser_lane_is_definite() {
        val code = { c: String -> """{"detail":{"code":"$c","message":"Document processing is unavailable. Please try again."}}""" }
        assertTrue(isDefiniteUploadRefusal(refusal(503, code("parser_unavailable"), retryAfter = "5")))
        assertTrue(isDefiniteUploadRefusal(refusal(503, code("parser_busy"), retryAfter = "1")))
        assertTrue(isDefiniteUploadRefusal(refusal(413, """{"detail":"too big"}""")))
        // Read before the body is consumed: the friendly copy still finds the same refusal after.
        val refused = refusal(503, code("parser_unavailable"), retryAfter = "5")
        assertTrue(isDefiniteUploadRefusal(refused))
        assertEquals("This is temporarily unavailable. Try again in 5 seconds.", friendlyWriteError(refused, "fallback"))
        assertFalse(isDefiniteUploadRefusal(refusal(503, code("kms_busy"), retryAfter = "1")))
        assertFalse(isDefiniteUploadRefusal(refusal(503, code("parser_unavailable"), mediaType = "text/html")))
        assertFalse(isDefiniteUploadRefusal(java.io.IOException("lost")))
    }
}
