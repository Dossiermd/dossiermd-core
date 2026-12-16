package com.dossiermd.ui

import com.dossiermd.data.offline.OfflinePolicy
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/** Read-budget copy. TWIN: web `readBudgetMessages.test.ts` ↔ iOS `ReadBudgetMessagesTests.swift`. */
class ReadBudgetMessagesTest {
    private val table = mapOf(
        "raw_window_too_large" to "Choose a shorter date range or use hourly or daily views to show this data.",
        "measurement_summary_too_large" to "Choose a shorter date range to calculate this summary.",
        "import_dedup_window_too_large" to "This file spans too much existing history to check for duplicates. Split it into shorter date ranges and try again.",
        "history_page_too_large" to "Choose fewer items per page. You can download the full record from Your data.",
        "invalid_history_cursor" to "This list changed. Reload it from the start.",
        "clinical_history_too_large" to "There is too much lab history to calculate this estimate. Download the full record from Your data.",
        "clinical_text_too_large" to "This field is too long. Use 16 KiB or less.",
    )

    private fun refusal(status: Int, body: String) = HttpException(
        Response.error<Any>(status, body.toResponseBody("application/json".toMediaType())),
    )

    @Test fun everyCodeHasItsExactSentenceOnlyAt422() {
        for ((code, message) in table) {
            assertEquals(message, readBudgetMessage(422, code))
            assertNull(readBudgetMessage(400, code))
            assertNull(readBudgetMessage(503, code))
        }
        assertNull(readBudgetMessage(422, "something_else"))
        assertNull(readBudgetMessage(422, null))
    }

    @Test fun readsTheCodeFromTheServersRefusal() {
        val error = refusal(422, """{"detail":{"code":"import_dedup_window_too_large","message":"x","max_readings":100000}}""")
        assertEquals(table["import_dedup_window_too_large"], readBudgetMessage(error))
        assertNull(readBudgetMessage(java.io.IOException("offline")))
        assertNull(readBudgetMessage(null))
    }

    @Test fun aBudgetRefusalIsNeverOfflineNorASessionEnd() {
        val error = refusal(422, """{"detail":{"code":"raw_window_too_large","message":"x","max_readings":100000}}""")
        assertFalse(OfflinePolicy.isUnreachable(error))
        assertFalse(OfflinePolicy.isSessionRejected(error))
    }
}
