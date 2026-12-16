package com.dossiermd.data

import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Test

/** An updated phone must still work against a server that predates the counted
 *  receipt and answers the plain array (`skipped_cloud = 0`). */
class MeasurementBatchOutTest {
    private val gson = Gson() // what GsonConverterFactory.create() uses
    private val row = """{"id":"m1","member_id":"p1","metric_type":"heart_rate","value":60.0,""" +
        """"unit":"bpm","measured_at":"2026-10-01T08:00:00Z","source":"health_app"}"""

    @Test fun countedReceiptDecodes() {
        val out = gson.fromJson("""{"measurements":[$row],"skipped_cloud":3}""", MeasurementBatchOut::class.java)
        assertEquals(listOf("m1"), out.measurements.map { it.id })
        assertEquals(3, out.skipped_cloud)
    }

    @Test fun olderServersPlainArrayDecodesWithNoSkips() {
        val out = gson.fromJson("[$row]", MeasurementBatchOut::class.java)
        assertEquals(listOf("m1"), out.measurements.map { it.id })
        assertEquals(0, out.skipped_cloud)
    }

    @Test fun aReceiptWithoutTheCountReadsAsNoSkips() {
        assertEquals(0, gson.fromJson("""{"measurements":[]}""", MeasurementBatchOut::class.java).skipped_cloud)
    }
}
