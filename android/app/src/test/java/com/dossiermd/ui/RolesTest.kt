package com.dossiermd.ui

import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/**
 * `friendlyWriteError` is the ONE mapper every form's error line goes through. Regression cover
 * for a bug where a transport failure used to surface OkHttp's own text ("failed to connect to
 * dossiermd.example.org/… (port 443) after 10000ms", "DossierMD is offline", "timeout") inside
 * Add medication / Add record / Add event. Offline is not an error the user can act on beyond
 * waiting, so it reads as one plain sentence — and it never claims the draft is gone.
 */
class RolesTest {
    @Test fun exportCleanup503UsesExactRetryCopy() {
        val expected = "We couldn't delete this export yet; please try again shortly."
        assertEquals(expected, EXPORT_DELETE_RETRY_MESSAGE)
        assertEquals(expected, friendlyWriteError(http(503, """{"detail":"artifact_cleanup_deferred"}"""), "Could not delete the export."))
        for ((status, detail) in listOf(409 to "artifact_cleanup_deferred", 503 to "artifact_cleanup_deferred_later")) {
            assertNotEquals(expected, friendlyWriteError(http(status, """{"detail":"$detail"}"""), "Could not delete the export."))
        }
    }

    // Twins: web UsersPage.test.tsx / PersonPage.test.tsx and iOS RoleAuthorityTests.swift.
    @Test fun membershipManagementRespectsTargetRank() {
        for (target in listOf("owner", "admin", "member", "viewer", null)) {
            assertEquals(true, canManageMembership("owner", target))
            assertEquals(target == "member" || target == "viewer", canManageMembership("admin", target))
            for (actor in listOf("member", "viewer", null)) assertEquals(false, canManageMembership(actor, target))
        }
    }

    @Test fun ownerInvitationsRequireAnOwner() {
        for (target in listOf("owner", "admin", "member", "viewer")) {
            assertEquals(true, canManageInvitation("owner", target))
            assertEquals(target != "owner", canManageInvitation("admin", target))
            for (actor in listOf("member", "viewer", null)) assertEquals(false, canManageInvitation(actor, target))
        }
    }

    private fun http(code: Int, body: String = "") =
        HttpException(Response.error<Any>(code, body.toResponseBody("application/json".toMediaType())))

    @Test
    fun `a transport failure reads as offline copy never as OkHttp text`() {
        val failures = listOf(
            ConnectException("failed to connect to dossiermd.example.org/203.0.113.7 (port 443) after 10000ms"),
            UnknownHostException("dossiermd.example.org"),
            SocketTimeoutException("timeout"),
            IOException("DossierMD is offline"), // the KnownOfflineApi sentinel
            IOException("write timed out after 6000 ms"), // the quick-log deadline
        )
        for (e in failures) {
            assertEquals(e.toString(), OFFLINE_WRITE_MESSAGE, friendlyWriteError(e, "Could not save"))
        }
    }

    /**
     * `IOException` is not a synonym for "offline". Local work raises it too — launching an
     * external viewer, reading a file — and the first cut of that fix mapped every one of them to the
     * offline sentence, so a document that would not open told a user with full signal that they
     * were offline. `DocumentHealthLaunchFailureTest` caught it, but only in a full-suite run.
     */
    @Test
    fun `a local IOException keeps its own message and never claims the user is offline`() {
        val local = listOf(
            IOException("Viewer unavailable"),
            IOException("No activity found to handle Intent"),
            java.io.FileNotFoundException("/data/user/0/com.dossiermd/cache/scan.dcm"),
        )
        for (e in local) {
            val shown = friendlyWriteError(e, "Couldn't open this document. Try again.")
            assertEquals(e.toString(), e.message, shown)
            assertNotEquals(e.toString(), OFFLINE_WRITE_MESSAGE, shown)
        }
        // A local failure with no message still falls back to the caller's sentence, not "offline".
        assertEquals(
            "Couldn't open this document. Try again.",
            friendlyWriteError(IOException(), "Couldn't open this document. Try again."),
        )
    }

    @Test
    fun `a transport failure wrapped in a local IOException is still offline`() {
        val wrapped = IOException("could not fetch", SocketTimeoutException("timeout"))
        assertEquals(OFFLINE_WRITE_MESSAGE, friendlyWriteError(wrapped, "Could not save"))
    }

    @Test
    fun `the offline copy is the agreed sentence`() {
        assertEquals("You're offline and this needs a connection. Your details are still here.", OFFLINE_WRITE_MESSAGE)
    }

    @Test
    fun `a session rejection wrapped in an IOException is not offline`() {
        // Some transport stacks wrap the HTTP response; a 401/403 inside is the server speaking,
        // so it must not be read back to the user as "you're offline".
        for (code in listOf(401, 403)) {
            val wrapped = IOException("wrapped", http(code))
            assertNotEquals(OFFLINE_WRITE_MESSAGE, friendlyWriteError(wrapped, "Could not save"))
        }
    }

    @Test
    fun `http failures keep their existing mapping`() {
        assertEquals(PERSON_RESERVED_COPY, friendlyWriteError(http(409, """{"detail":"person_reserved: raw"}"""), "x"))
        assertEquals(VIEW_ONLY_MESSAGE, friendlyWriteError(http(403, """{"detail":"read-only access"}"""), "x"))
        assertEquals(
            "This file failed a malware scan and was not saved.",
            friendlyWriteError(http(422, """{"detail":"malware_detected"}"""), "x"),
        )
        assertEquals("Could not save", friendlyWriteError(RuntimeException(), "Could not save"))
    }

    /**
     * The second half of that fix. Retrofit's own `e.message` is "HTTP 422 Client Error": a status
     * code is not a reason, and it was what every form showed. FastAPI always says why in
     * `detail`, so that is what the form reads back.
     */
    @Test
    fun `a rejected write reads back the server's own reason`() {
        val cases = listOf(
            // A plain-string detail — `raise HTTPException(400, "…")`, by far the common case.
            """{"detail":"That night is already logged."}""" to "That night is already logged.",
            // A 422 validation list. Each entry is named by the field it came from, because
            // "Field required" on its own does not say which field.
            """{"detail":[{"loc":["body","taken_at"],"msg":"Input should be a valid datetime","type":"datetime_parsing"}]}"""
                to "Taken at: Input should be a valid datetime",
            // Several problems at once — one per line, still sentences.
            """{"detail":[{"loc":["body","amount"],"msg":"Field required"},{"loc":["body","unit"],"msg":"Field required"}]}"""
                to "Amount: Field required\nUnit: Field required",
            // An envelope-only `loc` has no field worth naming.
            """{"detail":[{"loc":["body"],"msg":"Input should be a valid dictionary"}]}"""
                to "Input should be a valid dictionary",
            // An object detail carrying a message — `app/api/sleep.py`'s 409 shape.
            """{"detail":{"message":"That night is already logged.","entry_id":"n1"}}"""
                to "That night is already logged.",
        )
        for ((body, expected) in cases) {
            assertEquals(body, expected, friendlyWriteError(http(422, body), "Couldn't save the reading."))
        }
    }

    @Test
    fun `a rejection with no usable reason falls back to the caller's own sentence`() {
        val bodies = listOf(
            "", // no body at all
            "{}", // the shape a server sends when it has nothing to add
            """{"detail":""}""", // present but empty
            """{"detail":null}""",
            """{"detail":[]}""", // an empty validation list
            """{"detail":{"entry_id":"n1"}}""", // an object with nothing to read aloud
            "<html><body>502 Bad Gateway</body></html>", // a proxy answering, not the API
            "Service Unavailable", // not JSON at all
        )
        for (body in bodies) {
            assertEquals(
                body,
                "Couldn't save the reading.",
                friendlyWriteError(http(503, body), "Couldn't save the reading."),
            )
        }
    }

    /** The regression itself: whatever the server sends, a form never shows a status code. */
    @Test
    fun `no bare status code can reach a form`() {
        val bodies = listOf("", "{}", "null", """{"detail":null}""", "Service Unavailable")
        for (code in listOf(400, 403, 404, 409, 422, 500, 503)) {
            for (body in bodies) {
                val shown = friendlyWriteError(http(code, body), "Couldn't save the reading.")
                assertFalse("$code / $body -> $shown", shown.contains("HTTP $code"))
            }
        }
    }

    @Test
    fun `a 403 that is not the view-only membership still speaks the server's words`() {
        val shown = friendlyWriteError(
            http(403, """{"detail":"You do not have access to this person."}"""),
            "Couldn't save.",
        )
        assertEquals("You do not have access to this person.", shown)
        assertNotEquals(OFFLINE_WRITE_MESSAGE, shown)
        assertNotEquals(VIEW_ONLY_MESSAGE, shown)
    }

    /** Plain British-English sentences: no exclamation marks in the copy this mapper owns. */
    @Test
    fun `the copy this mapper owns reads as plain sentences`() {
        val owned = listOf(
            OFFLINE_WRITE_MESSAGE,
            VIEW_ONLY_MESSAGE,
            friendlyWriteError(http(422, """{"detail":"malware_detected"}"""), "x"),
            friendlyWriteError(http(422, """{"detail":"malware_scanner_unavailable"}"""), "x"),
        )
        for (line in owned) assertFalse(line, line.contains("!"))
    }

    /** An answer AppGson refuses names our own fields, which means nothing to a person. */
    @Test fun anUnreadableAnswerShowsTheFallback() {
        assertEquals(
            "Couldn't save.",
            friendlyWriteError(com.google.gson.JsonParseException("DocumentOut.id is missing"), "Couldn't save."),
        )
    }
}
