package com.dossiermd.data

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException

/**
 * Why DossierMD refused a token refresh. The backend answers every refusal as
 * `{"detail":{"code":"refresh_expired|invalid|revoked|device_revoked","message":...}}`; only
 * `refresh_expired` may keep the offline vault and queue. Anything that is not DossierMD's own
 * JSON 401/403, or that we cannot read, is UNKNOWN, and UNKNOWN wipes as every refusal did before.
 * TWIN: ios/DossierMD/Data/SessionEnd.swift.
 */
class RefreshRefusalTest {
    private fun httpError(code: Int, contentType: String, body: String) =
        HttpException(retrofit2.Response.error<Any>(code, body.toResponseBody(contentType.toMediaType())))

    private fun refusal(code: String) =
        httpError(401, "application/json", """{"detail":{"code":"$code","message":"no"}}""")

    @Test fun eachJsonCodeMapsToItsRefusal() {
        assertEquals(RefreshRefusal.EXPIRED, RefreshRefusal.of(refusal("refresh_expired")))
        assertEquals(RefreshRefusal.REVOKED, RefreshRefusal.of(refusal("revoked")))
        assertEquals(RefreshRefusal.DEVICE_REVOKED, RefreshRefusal.of(refusal("device_revoked")))
        assertEquals(RefreshRefusal.INVALID, RefreshRefusal.of(refusal("invalid")))
    }

    @Test fun aJson403CarriesItsCodeToo() {
        assertEquals(
            RefreshRefusal.REVOKED,
            RefreshRefusal.of(httpError(403, "application/json", """{"detail":{"code":"revoked"}}""")),
        )
    }

    @Test fun aSharedRefreshRefusalCanBeReadByEveryWaiterWithoutConsumingIt() {
        val error = refusal("refresh_expired")
        repeat(20) { assertEquals(RefreshRefusal.EXPIRED, RefreshRefusal.of(error)) }
        assertTrue(error.response()!!.errorBody()!!.string().contains("refresh_expired"))
    }

    @Test fun aRefusalWrappedInAnotherExceptionIsStillRead() {
        val wrapped = java.io.IOException("wrapped", refusal("refresh_expired"))
        assertEquals(RefreshRefusal.EXPIRED, RefreshRefusal.of(wrapped))
    }

    @Test fun anythingUnreadableIsUnknown() {
        val unknown = listOf(
            httpError(401, "application/json", """{"detail":"Invalid refresh token"}"""),
            httpError(401, "application/json", """{"detail":{"message":"no code"}}"""),
            httpError(401, "application/json", """{"detail":{"code":"something_new"}}"""),
            httpError(401, "application/json", "not json at all"),
            httpError(401, "text/html", """{"detail":{"code":"refresh_expired"}}"""),
            httpError(401, "text/html", "<html><body>Sign in to continue</body></html>"),
            httpError(503, "application/json", """{"detail":{"code":"refresh_expired"}}"""),
            java.io.IOException("DossierMD is offline"),
            java.net.SocketTimeoutException("timeout"),
            null,
        )
        unknown.forEach { assertEquals("for $it", RefreshRefusal.UNKNOWN, RefreshRefusal.of(it)) }
    }

    @Test fun onlyAnExpiredRefreshKeepsOfflineData() {
        RefreshRefusal.entries.forEach {
            assertEquals("$it", it == RefreshRefusal.EXPIRED, it.keepsOfflineData)
        }
    }

    @Test fun fromCodeNeverMatchesUnknownsNullCode() {
        assertEquals(RefreshRefusal.UNKNOWN, RefreshRefusal.fromCode(null))
        assertEquals(RefreshRefusal.UNKNOWN, RefreshRefusal.fromCode(""))
        assertEquals(RefreshRefusal.EXPIRED, RefreshRefusal.fromCode("refresh_expired"))
    }

    // TWIN: RefreshRefusalTests.testRecoveryResponsesAreNotSessionEnds.
    @Test fun recoveryResponsesAreNotSessionEnds() {
        for ((status, type, code) in listOf(
            Triple(409, "application/json", "refresh_superseded"),
            Triple(429, "application/json", "refresh_retry_limit"),
            Triple(503, "application/json", "security_store_unavailable"),
            Triple(503, "application/json", "network_blocked"),
            Triple(401, "text/html", "proxy"), Triple(403, "text/html", "proxy"),
        )) {
            val error = httpError(status, type, """{"detail":{"code":"$code"}}""")
            assertFalse(com.dossiermd.data.offline.OfflinePolicy.isApiRejection(error))
            assertFalse(RefreshRefusal.of(error).keepsOfflineData)
        }
        assertFalse(RefreshRefusal.fromCode("refresh_superseded").keepsOfflineData)
        assertTrue(RefreshRefusal.fromCode("refresh_expired").keepsOfflineData)
    }

    @Test fun passwordChangedWithoutTokensIsNotAnIOException() {
        // An IOException reads as "offline" to OfflinePolicy; a password change that came back with
        // no tokens is DossierMD answering, and must not be retried or queued as a lost connection.
        val e: Throwable = PasswordChangedWithoutTokens()
        assertFalse(e is java.io.IOException)
        assertTrue(e is Exception)
    }
}
