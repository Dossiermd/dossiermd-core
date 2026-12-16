package com.dossiermd.ui

import com.google.gson.JsonParser
import java.io.File
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// TWIN: web/src/lib/quotaMessages.test.ts ↔ ios/DossierMDTests/QuotaMessagesTests.swift,
// all on tests/fixtures/quota_messages_v1.json.
class QuotaMessagesTest {
    private val fixture = sequenceOf(File("../tests/fixtures/quota_messages_v1.json"), File("../../tests/fixtures/quota_messages_v1.json"))
        .first { it.exists() }.readText().let { JsonParser.parseString(it).asJsonObject }

    private fun http(status: Int, body: String, contentType: String = "application/json", retryAfter: String? = null): HttpException {
        val raw = okhttp3.Response.Builder().code(status).message("x").protocol(Protocol.HTTP_1_1)
            .request(Request.Builder().url("http://localhost/").build())
            .header("Content-Type", contentType)
            .apply { retryAfter?.let { header("Retry-After", it) } }
            .build()
        return HttpException(Response.error<Any>(body.toResponseBody(contentType.toMediaType()), raw))
    }

    private fun coded(status: Int, code: String, retryAfter: String? = null) =
        http(status, """{"detail":{"code":"$code","message":"server copy"}}""", retryAfter = retryAfter)

    @Test fun everyExactMessageIsPinnedVerbatim() {
        val refusals = fixture.getAsJsonArray("refusals").map { it.asJsonObject }
        assertEquals(
            listOf(MEMBER_LIMIT_MESSAGE, USER_LIMIT_MESSAGE, STORAGE_LIMIT_MESSAGE, FAMILY_ALREADY_EXISTS_MESSAGE, PERSON_CREATION_LIMIT_MESSAGE),
            refusals.map { it["message"].asString },
        )
        for (r in refusals) assertEquals(r["message"].asString, quotaMessage(r["status"].asInt, r["code"].asString))
    }

    @Test fun aWrongStatusAnUnknownCodeOrNoCodeIsNotAQuotaRefusal() {
        for (e in fixture.getAsJsonArray("not_quota").map { it.asJsonObject }) {
            val code = e["code"].takeIf { !it.isJsonNull }?.asString
            assertNull("${e["status"]} $code", quotaMessage(e["status"].asInt, code))
        }
    }

    @Test fun theDailyPersonLimitCarriesTheServersOwnWait() {
        val now = 1_767_225_600.0
        for (w in fixture.getAsJsonArray("waits").map { it.asJsonObject }) {
            val wait = parseAuthRetry(w["retry_after_seconds"].asLong.toString(), null, now)
            assertEquals(w["text"].asString, quotaRefusalText(429, "person_creation_limit", wait, "unused"))
        }
        val wait = parseAuthRetry("3600", null, now)
        assertEquals(MEMBER_LIMIT_MESSAGE, quotaRefusalText(409, "member_limit_reached", wait, "x"))
        assertEquals(PERSON_CREATION_LIMIT_MESSAGE, quotaRefusalText(429, "person_creation_limit", null, "x"))
    }

    @Test fun onlyDossierMDsOwnJsonAnswerIsAQuotaRefusal() {
        assertEquals(MEMBER_LIMIT_MESSAGE, quotaRefusalOf(coded(409, "member_limit_reached")))
        assertNull(quotaRefusalOf(http(409, """{"detail":{"code":"member_limit_reached"}}""", "text/html")))
        assertNull(quotaRefusalOf(http(403, """{"detail":"read-only access"}""")))
        assertNull(quotaRefusalOf(coded(403, "member_limit_reached")))
        assertNull(quotaRefusalOf(IllegalStateException("member_limit_reached")))
    }

    @Test fun theCanonicalWriteErrorShowsTheFixedCopy() {
        assertEquals(MEMBER_LIMIT_MESSAGE, friendlyWriteError(coded(409, "member_limit_reached"), "fallback"))
        assertEquals(USER_LIMIT_MESSAGE, friendlyWriteError(coded(409, "user_limit_reached"), "fallback"))
        assertEquals(STORAGE_LIMIT_MESSAGE, friendlyWriteError(coded(413, "storage_limit_reached"), "fallback"))
        assertEquals(FAMILY_ALREADY_EXISTS_MESSAGE, friendlyWriteError(coded(409, "family_already_exists"), "fallback"))
        assertEquals(
            "$PERSON_CREATION_LIMIT_MESSAGE Try again in 60 minutes.",
            friendlyWriteError(coded(429, "person_creation_limit", retryAfter = "3600"), "fallback"),
        )
        // The wrong status keeps the old behaviour: the server's own sentence.
        assertEquals("server copy", friendlyWriteError(coded(409, "storage_limit_reached"), "fallback"))
        // An appliance's HTML page is not a quota refusal.
        assertEquals("fallback", friendlyWriteError(http(413, "<html>Request Entity Too Large</html>", "text/html"), "fallback"))
    }

    @Test fun aClaimRefusedForALoginSeatSaysSo() {
        assertEquals(USER_LIMIT_MESSAGE, claimPermissionError(coded(409, "user_limit_reached")))
        assertEquals(USER_LIMIT_MESSAGE, claimPermissionError(coded(409, "user_limit_reached"), mint = true))
    }

    @Test fun aRecordedDailyLimitKeepsItsSentenceBeforeTheWait() {
        val state = AuthRetryState(clock = { 1_767_225_600.0 })
        state.record("save", coded(429, "person_creation_limit", retryAfter = "120"))
        assertEquals("$PERSON_CREATION_LIMIT_MESSAGE Try again in 2 minutes.", state.message("save"))
    }
}
