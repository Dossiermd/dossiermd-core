package com.dossiermd.ui

import com.dossiermd.data.DocumentUpdate
import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.File
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// TWIN: web/src/lib/documentReview.test.ts ↔ ios/DossierMDTests/DocumentReviewTests.swift,
// all on tests/fixtures/document_review_v1.json.
class DocumentReviewTest {
    private val fixture = sequenceOf(File("../tests/fixtures/document_review_v1.json"), File("../../tests/fixtures/document_review_v1.json"))
        .first { it.exists() }.readText().let { JsonParser.parseString(it).asJsonObject }

    private fun cases(name: String) = fixture.getAsJsonArray(name).map { it.asJsonObject }
    private fun JsonObject.int(key: String): Int? = get(key)?.takeIf { !it.isJsonNull }?.asInt
    private fun JsonObject.str(key: String): String? = get(key)?.takeIf { !it.isJsonNull }?.asString
    private fun json(body: DocumentUpdate?): JsonElement = JsonParser.parseString(Gson().toJson(body))

    private fun http(status: Int, body: String, contentType: String = "application/json"): HttpException {
        val raw = okhttp3.Response.Builder().code(status).message("x").protocol(Protocol.HTTP_1_1)
            .request(Request.Builder().url("http://localhost/").build())
            .header("Content-Type", contentType).build()
        return HttpException(Response.error<Any>(body.toResponseBody(contentType.toMediaType()), raw))
    }

    @Test fun everyCopyConstantIsPinnedVerbatim() {
        val copy = fixture.getAsJsonObject("copy")
        val expected = mapOf(
            "mark_review_complete" to MARK_REVIEW_COMPLETE,
            "review_marked_complete" to REVIEW_MARKED_COMPLETE,
            "previously_reviewed" to PREVIOUSLY_REVIEWED,
            "reopen_review" to REOPEN_REVIEW,
            "refresh_suggestions" to REFRESH_SUGGESTIONS,
            "review_helper" to REVIEW_HELPER,
            "review_changed_message" to REVIEW_CHANGED_MESSAGE,
            "review_upgrade_message" to REVIEW_UPGRADE_MESSAGE,
            "review_mark_failed" to REVIEW_MARK_FAILED,
            "review_reopen_failed" to REVIEW_REOPEN_FAILED,
            "panel_saved_review_open" to PANEL_SAVED_REVIEW_OPEN,
            "panel_saved" to PANEL_SAVED,
        )
        assertEquals(expected.keys, copy.keySet())
        for ((key, value) in expected) assertEquals(key, copy[key].asString, value)
    }

    @Test fun pinsOnlyAReviewableWholeVersion() {
        for (c in cases("pin")) {
            assertEquals(c["id"].asString, ReviewPin(c.int("expected")), pinReview(c.str("parse_status"), c.int("version")))
        }
    }

    @Test fun aSuggestionWithAnotherVersionRetiresThePin() {
        for (c in cases("observe")) {
            val pin = ReviewPin(c.int("pin_version"), c["pin_stale"].asBoolean)
            assertEquals(c["id"].asString, c["expected_stale"].asBoolean, observePreviewVersion(pin, c.int("preview_version")).stale)
        }
        assertEquals(ReviewPin(7, stale = true), observePreviewVersion(ReviewPin(7), 8))
        assertEquals(ReviewPin(7, stale = true), retireReview(ReviewPin(7)))
    }

    @Test fun theCompletionBodyCarriesThePinnedVersionOrNothing() {
        for (c in cases("complete_body")) {
            val body = completeReviewBody(ReviewPin(c.int("pin_version"), c["pin_stale"].asBoolean))
            if (c["expected"].isJsonNull) assertNull(c["id"].asString, body)
            else assertEquals(c["id"].asString, c["expected"], json(body))
        }
        assertEquals(fixture["reopen_body"], json(reopenReviewBody()))
    }

    @Test fun theStatusNeverClaimsALegacyMarkWasAFullReview() {
        for (c in cases("status_label")) {
            assertEquals(c["id"].asString, c.str("expected"), reviewStatusLabel(c.str("reviewed_at"), c.str("method")))
        }
    }

    @Test fun onlyTheTwoExact409CodesAreRefusals() {
        for (r in cases("refusals")) {
            val code = r["code"].asString
            assertEquals(code, documentReviewRefusal(r["status"].asInt, code))
            assertEquals(r["message"].asString, documentReviewRefusalMessage(code))
            assertEquals(code, documentReviewRefusalOf(http(409, """{"detail":{"code":"$code","message":"server copy"}}""")))
        }
        for (r in cases("not_refusals")) assertNull("$r", documentReviewRefusal(r["status"].asInt, r.str("code")))
        // A proxy's HTML 409 or a plain-string detail is an ordinary failure.
        assertNull(documentReviewRefusalOf(http(409, "<html>document_review_changed</html>", "text/html")))
        assertNull(documentReviewRefusalOf(http(409, """{"detail":"document_review_changed"}""")))
        assertNull(documentReviewRefusalOf(java.io.IOException("offline")))
        assertNull(documentReviewRefusalOf(null))
    }

    @Test fun aPanelSaveSaysTheReviewIsStillOpen() {
        for (c in cases("panel_saved")) assertEquals(c["id"].asString, c["expected"].asString, panelSavedMessage(c.str("reviewed_at")))
        assertTrue(isReviewable("skipped"))
        assertFalse(isReviewable("pending"))
    }
}
