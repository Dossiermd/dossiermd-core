package com.dossiermd.data

import com.dossiermd.ui.SECURITY_STORE_UNAVAILABLE
import com.dossiermd.ui.authWaitMessage
import com.dossiermd.ui.readFailure
import okhttp3.Headers.Companion.headersOf
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

class AuthRetryMetadataTest {
    private fun error(status: Int, body: String, retry: String? = null, requestId: String? = null): HttpException {
        val raw = okhttp3.Response.Builder().request(okhttp3.Request.Builder().url("https://example.test/auth/login").build())
            .protocol(okhttp3.Protocol.HTTP_1_1).code(status).message("Refused")
            .headers(if (retry == null) headersOf() else headersOf("Retry-After", retry))
            .apply { if (requestId != null) header("X-Request-ID", requestId) }.build()
        return HttpException(Response.error<Any>(body.toResponseBody("application/json".toMediaType()), raw))
    }

    @Test fun headerWinsAndMetadataNeverConsumesTheBody() {
        val body = """{"detail":{"retry_after_seconds":999,"message":"denied"}}"""
        val e = error(429, body, "120")
        assertEquals(120L, authRetry(e, 1_000.0)!!.retryAfterSeconds)
        assertEquals(120L, authRetry(e, 1_000.0)!!.retryAfterSeconds)
        assertEquals(body, e.response()!!.errorBody()!!.string())
    }

    @Test fun requestReferenceAndRetryMetadataSurviveEitherInspectionOrder() {
        val reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
        val cases = listOf(
            Triple(429, """{"detail":{"retry_after_seconds":999,"message":"denied"}}""", 120L),
            Triple(503, """{"detail":{"code":"security_store_unavailable","message":"unavailable"}}""", 5L),
        )
        for ((status, body, seconds) in cases) {
            for (referenceFirst in listOf(true, false)) {
                val e = error(status, body, if (status == 429) "120" else null, requestId = reference)
                if (referenceFirst) assertEquals(reference, readFailure(e).requestId)
                assertEquals(seconds, authRetry(e, 1_000.0)!!.retryAfterSeconds)
                assertEquals(reference, readFailure(e).requestId)
                assertEquals(seconds, authRetry(e, 1_000.0)!!.retryAfterSeconds)
                assertEquals(body, e.response()!!.errorBody()!!.string())
            }
        }
    }

    @Test fun old429FallsBackAndStructured503IsFiveSeconds() {
        assertEquals(60L, authRetry(error(429, "{}"), 1_000.0)!!.retryAfterSeconds)
        val retry = authRetry(error(503, """{"detail":{"code":"security_store_unavailable","message":"unavailable"}}"""), 1_000.0)!!
        assertEquals(5L, retry.retryAfterSeconds)
        assertEquals(SECURITY_STORE_UNAVAILABLE, authWaitMessage(retry, "unused"))
        assertNull(authRetry(error(503, "{}"), 1_000.0))
    }

    @Test fun missingHeaderUsesNumericBodyButInvalidPresentHeaderRemainsAuthoritative() {
        val body = """{"detail":{"retry_after_seconds":120}}"""
        assertEquals(120L, authRetry(error(429, body), 1_000.0)!!.retryAfterSeconds)
        assertEquals(60L, authRetry(error(429, body, "garbage"), 1_000.0)!!.retryAfterSeconds)
        assertEquals(60L, authRetry(error(429, """{"detail":{"retry_after_seconds":"120"}}"""), 1_000.0)!!.retryAfterSeconds)
    }

    @Test fun deferredCarrierIsOfflineAndHasNoHttpCause() {
        val retry = authRetry(error(429, "{}", "120"), 1_000.0)!!
        val e = RefreshDeferredIOException(retry)
        assertEquals("DossierMD is offline", e.message)
        assertNull(e.cause)
        assertTrue(com.dossiermd.data.offline.OfflinePolicy.isUnreachable(e))
        assertFalse(com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(e))
        assertSame(retry, authRetry(e, 1_001.0))
    }
}
