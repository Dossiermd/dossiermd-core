package com.dossiermd.data

import com.google.gson.Gson
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test

// TWIN: iOS DossierMDTests/AuthContractTests.swift. No new fields in ordinary requests.
class AuthContractTest {
    private val gson = Gson()

    @Test fun newErrorsDecodeWithoutOptionalPartBFields() {
        val retry = gson.fromJson("""{"detail":{"code":"rate_limited","message":"Wait","retry_after_seconds":2}}""", RateLimitError::class.java)
        assertEquals(2, retry.detail.retry_after_seconds)
        assertNull(retry.detail.next_action)
        assertNull(retry.detail.email_link_available)
        val busy = gson.fromJson("""{"detail":{"code":"resource_busy","message":"Try again"}}""", SecurityStoreError::class.java)
        assertEquals("resource_busy", busy.detail.code)
        val large = gson.fromJson("""{"detail":{"code":"payload_too_large","message":"Too large"}}""", PayloadError::class.java)
        assertEquals("payload_too_large", large.detail.code)
    }

    @Test fun previousSuccessAndErrorBodiesStayUsable() {
        val session = gson.fromJson("""{"access_token":"old-access","refresh_token":"old-refresh","token_type":"bearer"}""", TokenPair::class.java)
        assertEquals("old-access", session.access_token)
        val result = gson.fromJson("""{"totp_required":true,"challenge":"old-challenge"}""", LoginResult::class.java)
        assertEquals("old-challenge", result.challenge)
        for (status in listOf(400, 413, 429, 503)) {
            val body = """{"detail":"Old server message"}""".toResponseBody("application/json".toMediaType())
            val failure = retrofit2.HttpException(retrofit2.Response.error<Any>(status, body))
            assertEquals("Old server message", peekErrorDetail(failure)?.asString)
            assertFalse(com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(failure))
        }
    }
}
