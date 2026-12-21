package com.dossiermd.ui

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// TWIN: web src/pages/CyclePage.test.tsx ↔ ios/DossierMDTests/CycleDayConflictTests.swift;
// the copy is pinned against the server's message by tests/test_cycle_day_conflict.py.
class CycleDayConflictTest {
    private fun http(status: Int, body: String, contentType: String = "application/json"): HttpException {
        val raw = okhttp3.Response.Builder().code(status).message("x").protocol(Protocol.HTTP_1_1)
            .request(Request.Builder().url("http://localhost/").build())
            .header("Content-Type", contentType)
            .build()
        return HttpException(Response.error<Any>(body.toResponseBody(contentType.toMediaType()), raw))
    }

    private val conflict = """{"detail":{"code":"cycle_day_conflict","message":"x"}}"""

    @Test fun only_dossiermds_own_cycle_day_conflict_is_one() {
        assertTrue(isCycleDayConflict(http(409, conflict)))
        assertFalse(isCycleDayConflict(http(409, conflict, "text/html")))
        assertFalse(isCycleDayConflict(http(422, conflict)))
        assertFalse(isCycleDayConflict(http(409, """{"detail":"idempotency key reused"}""")))
        assertFalse(isCycleDayConflict(IllegalStateException("offline")))
    }

    @Test fun the_copy_is_byte_identical() {
        assertEquals("This day changed on another device. Review it before saving.", CYCLE_DAY_CONFLICT)
        assertEquals("Your last save of this day hasn't sent yet.", CYCLE_DAY_SENDING)
    }
}
