package com.dossiermd.ui

import com.google.gson.JsonParser
import org.junit.Assert.*
import java.io.File
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

// TWIN: web/src/lib/authMessages.test.ts ↔ ios/DossierMDTests/AuthMessagesTests.swift.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class AuthMessagesTest {
    @Test fun signinCodeUsesWholeAsciiCrockfordFixture() {
        val json = javaClass.getResourceAsStream("/auth_messages_v1.json")!!
            .bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
        for (element in json["signinCodeCases"].asJsonArray) {
            val row = element.asJsonObject
            assertEquals(row.toString(), row["code"].takeUnless { it.isJsonNull }?.asString,
                AuthMessages.normalizeSigninCode(row["input"].asString))
        }
    }

    @Test fun sharedVectorsKeepFieldsAndCopyIdentical() {
        val fixture = sequenceOf(File("../tests/fixtures/password_policy_errors.json"), File("../../tests/fixtures/password_policy_errors.json"))
            .first { it.exists() }
        val vectors = JSONObject(fixture.readText())
        assertEquals(vectors.getString("hint"), AuthMessages.PASSWORD_HINT)
        assertEquals("Use 12 to 256 characters.", AuthMessages.PASSWORD_LENGTH_MESSAGE)
        val cases = vectors.getJSONArray("cases")
        for (i in 0 until cases.length()) {
            val vector = cases.getJSONObject(i)
            val issue = AuthMessages.passwordPolicyError(vector.getInt("status"), vector.opt("detail"))
            if (vector.isNull("expected")) assertNull("case $i", issue)
            else {
                val expected = vector.getJSONObject("expected")
                assertEquals("case $i", expected.getString("field"), issue?.field)
                assertEquals("case $i", expected.getString("message"), issue?.message)
            }
        }
    }

    @Test fun policy422DoesNotBlameTheCurrentPassword() {
        val body = """{"detail":{"code":"password_contains_context","field":"new_password","message":"untrusted"}}"""
        val error = HttpException(Response.error<Any>(422, body.toResponseBody("application/json".toMediaType())))
        assertEquals(AuthMessages.PASSWORD_PREDICTABLE_MESSAGE, changePasswordFailureMessage(error))
        val detail = JSONObject(body).getJSONObject("detail")
        assertNull(AuthMessages.passwordPolicyError(403, detail))
        assertNull(AuthMessages.passwordPolicyError(HttpException(Response.error<Any>(422,
            "not JSON".toResponseBody("application/json".toMediaType())))))
    }

    @Test fun requiredAndInvalidFactorsUseTheServerDetail() {
        val json = javaClass.getResourceAsStream("/auth_messages_v1.json")!!
            .bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
        for (element in json["reauthFactorCases"].asJsonArray) {
            val row = element.asJsonObject
            val body = """{"detail":${row["detail"]}}""".toResponseBody("application/json".toMediaType())
            val error = retrofit2.HttpException(retrofit2.Response.error<Any>(row["status"].asInt, body))
            val expected = row["copy"].takeUnless { it.isJsonNull }?.asString
            assertEquals(row.toString(), expected, reauthFactorMessage(error))
            // A factor refusal never ends the session; the fixture's 403 row is there to prove the
            // factor copy stays 400-only, and DossierMD's own 403 still ends a session.
            assertEquals(row.toString(), row["status"].asInt == 403,
                com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(error))
            assertEquals(row["detail"], com.dossiermd.data.peekErrorDetail(error)) // Mapping must not consume the body.
        }
    }

    @Test fun fixtureCopyAndDeadlines() {
        val json = javaClass.getResourceAsStream("/auth_messages_v1.json")!!
            .bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
        val now = json["now"].asDouble
        for (element in json["cases"].asJsonArray) {
            val row = element.asJsonObject
            fun text(key: String) = row[key].takeUnless { it == null || it.isJsonNull }?.asString
            val retry = parseAuthRetry(text("header"), text("date"), now)
            assertEquals(row.toString(), row["seconds"].asLong, retry.retryAfterSeconds)
            assertEquals(now + row["seconds"].asDouble, retry.deadlineEpochSeconds, 0.0)
            assertEquals(row["copy"].asString, authWaitMessage(retry, "FORMATTED_DEADLINE"))
        }
        val constants = json["constants"].asJsonObject
        for ((key, value) in mapOf(
            "INVALID_SIGNIN" to INVALID_SIGNIN,
            "EMAIL_ALTERNATIVE" to EMAIL_ALTERNATIVE,
            "EMAIL_LINK_REQUESTED" to EMAIL_LINK_REQUESTED,
            "PASSKEY_CANCELLED" to PASSKEY_CANCELLED,
            "SECURITY_STORE_UNAVAILABLE" to SECURITY_STORE_UNAVAILABLE,
            "RESET_INVALID" to RESET_INVALID,
            "TOTP_USED" to TOTP_USED,
            "SESSION_REUSE_TITLE" to SESSION_REUSE_TITLE,
            "SESSION_REUSE_NOTICE" to SESSION_REUSE_NOTICE,
            "TWOFA_ENABLED_TITLE" to TWOFA_ENABLED_TITLE,
            "TWOFA_ENABLED_NOTICE" to TWOFA_ENABLED_NOTICE,
            "TWOFA_DISABLED_TITLE" to TWOFA_DISABLED_TITLE,
            "TWOFA_DISABLED_NOTICE" to TWOFA_DISABLED_NOTICE,
            "TWOFA_REISSUE_TITLE" to TWOFA_REISSUE_TITLE,
            "TWOFA_RECOVERY_REISSUE" to TWOFA_RECOVERY_REISSUE,
            "REFRESH_SUPERSEDED" to REFRESH_SUPERSEDED,
            "RECOVERY_SAVED_LABEL" to RECOVERY_SAVED_LABEL,
            "RECOVERY_FINISH" to RECOVERY_FINISH,
            "RECOVERY_REPLACED" to RECOVERY_REPLACED,
            "RECOVERY_ACK_RETRY" to RECOVERY_ACK_RETRY,
            "RECOVERY_NOT_SHOWN" to RECOVERY_NOT_SHOWN,
            "CHANGE_NOT_SAVED" to CHANGE_NOT_SAVED,
            "SECRET_KEY_UNCONFIRMED" to SECRET_KEY_UNCONFIRMED,
            "SECRET_KEY_SAVED" to SECRET_KEY_SAVED,
            "RECOVERY_REISSUE_WARNING" to RECOVERY_REISSUE_WARNING,
            "RECOVERY_GET_NEW" to RECOVERY_GET_NEW,
            "LINK_CHECKS_UNAVAILABLE" to LINK_CHECKS_UNAVAILABLE,
            "LEGACY_LINK_RETIRED" to LEGACY_LINK_RETIRED,
            "PASSKEY_FACTOR_UNAVAILABLE" to PASSKEY_FACTOR_UNAVAILABLE,
            "PASSKEY_FACTOR_CANCELLED" to PASSKEY_FACTOR_CANCELLED,
            "PASSKEY_REQUIRED" to PASSKEY_REQUIRED,
            "RESET_HOLD_PROOF_REQUIRED" to RESET_HOLD_PROOF_REQUIRED,
            "RESET_HOLD_PASSKEY_TOO_NEW" to RESET_HOLD_PASSKEY_TOO_NEW,
            "REAUTH_WRONG_PASSWORD" to REAUTH_WRONG_PASSWORD,
            "DEVICE_CLOCK_WRONG" to DEVICE_CLOCK_WRONG,
        )) assertEquals(key, constants[key].asString, value)
        for (element in json["resetHoldNoticeCases"].asJsonArray) {
            val row = element.asJsonObject
            fun opt(key: String) = row[key]?.takeUnless { it.isJsonNull }?.asString
            assertEquals(row.toString(), row["title"].asString to row["body"].asString,
                resetHoldNotice(opt("kind"), opt("banner")))
        }
        for (element in json["deviceClockCases"].asJsonArray) {
            val row = element.asJsonObject
            assertEquals(row.toString(), row["outside"].asBoolean,
                epochOutsideDeviceClock(row["now"].asLong, row["issued_at"].asLong, row["expires_at"].asLong))
        }
        for (element in json["remainingCases"].asJsonArray) {
            val row = element.asJsonObject
            val remaining = row["remaining"].asDouble
            assertEquals(row["seconds"].asLong,
                remainingAuthRetry(AuthRetry(120, now + remaining, false), now).retryAfterSeconds)
        }
    }

    @Test fun remainingSecondsRoundUpAndExactlyADayIsRelative() {
        val state = AuthRetryState { 1_000.25 }
        state.recordRetry("password", parseAuthRetry("61", null, 1_000.25))
        assertEquals("Too many attempts. Try again in 2 minutes.", state.message("password", 1_001.0))
        assertFalse(state.canRetry("password", 1_061.0))
        assertTrue(state.canRetry("password", 1_061.25))
        assertEquals("Retry", state.label("password", "Sign in", 1_061.25))
        assertEquals("", state.errorMessage("stale countdown", 1_061.25, "password"))
        state.record("password", java.io.IOException("offline"))
        assertEquals("offline", state.errorMessage("offline", 1_061.25, "password"))
        assertEquals("Too many attempts. Try again in 1440 minutes.", authWaitMessage(parseAuthRetry("86400", null, 0.0), "date"))
    }

    @Test fun actionWaitsAreIndependentStickyAndExplicitlyCleared() {
        val state = AuthRetryState { 1_000.0 }
        state.recordRetry("password", parseAuthRetry("120", null, 1_000.0))
        assertFalse(state.canRetry("password", 1_001.0))
        assertTrue(state.canRetry("reset", 1_001.0))
        assertTrue(state.canRetry("passkey", 1_001.0))
        state.record("reset", java.io.IOException("offline"))
        assertEquals("Too many attempts. Try again in 2 minutes.", state.errorMessage("old", 1_001.0, "password"))
        state.record("password", java.io.IOException("offline"))
        assertFalse(state.canRetry("password", 1_001.0))
        state.clear("password")
        assertEquals("Sign in", state.label("password", "Sign in", 1_001.0))
    }

    @Test fun ownerRefusalCannotShortenAnOrdinaryActionWait() {
        val state = AuthRetryState { 1_000.0 }
        state.recordRetry("password", parseAuthRetry("120", null, 1_000.0))
        state.recordRetry("password", parseAuthRetry("5", null, 1_000.0))
        assertFalse(state.canRetry("password", 1_119.99))
        assertTrue(state.canRetry("password", 1_120.0))
    }

    @Test fun deferredRefreshBlocksOnlyRevocationUntilItsExactDeadline() {
        var now = 1_000.0
        val state = AuthRetryState { now }
        val retry = parseAuthRetry("120", null, now)
        state.record("revoke", com.dossiermd.data.RefreshDeferredIOException(retry))
        assertEquals("Too many attempts. Try again in 2 minutes.", state.message("revoke"))
        assertTrue(state.canRetry("create"))
        now = 1_119.99
        assertFalse(state.canRetry("revoke"))
        now = 1_120.0
        assertTrue(state.canRetry("revoke"))
        assertEquals("Retry", state.label("revoke", "Revoke key"))
        assertNull(state.message("revoke"))
        state.record("revoke", java.io.IOException("ordinary failure"))
        assertEquals("ordinary failure", state.errorMessage("ordinary failure", now, "revoke"))
    }

    @Test fun longWaitUsesAccountTimezoneAndDateStyle() {
        val oldDate = DateFormatPrefs.dateStyle
        val oldTime = DateFormatPrefs.timeStyle
        val oldZone = DateFormatPrefs.timeZone
        try {
            val json = javaClass.getResourceAsStream("/auth_messages_v1.json")!!
                .bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
            for (element in json["dateCases"].asJsonArray) {
                val row = element.asJsonObject
                DateFormatPrefs.dateStyle = row["dateFormat"].asString
                DateFormatPrefs.timeStyle = if (row["timeFormat"].asString == "24h") "h24" else "h12"
                DateFormatPrefs.timeZone = row["zone"].asString
                assertEquals(row["formatted"].asString.replace(", ", " "),
                    formatAuthRetryDeadline(AuthRetry(86401, row["epoch"].asDouble, true)))
            }
        } finally {
            DateFormatPrefs.dateStyle = oldDate
            DateFormatPrefs.timeStyle = oldTime
            DateFormatPrefs.timeZone = oldZone
        }
    }
}
