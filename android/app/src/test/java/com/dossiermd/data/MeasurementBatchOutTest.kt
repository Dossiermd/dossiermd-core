package com.dossiermd.data

import org.junit.Assert.assertEquals
import org.junit.Test

/** An updated phone must still work against a server that predates the counted
 *  receipt and answers the plain array (`skipped_cloud = 0`). */
class MeasurementBatchOutTest {
    private val gson = AppGson
    private val row = """{"id":"m1","member_id":"p1","metric_type":"heart_rate","value":60.0,""" +
        """"unit":"bpm","measured_at":"2026-10-01T08:00:00Z","source":"health_app"}"""

    @Test fun countedReceiptDecodes() {
        val out = gson.fromJson("""{"measurements":[$row],"skipped_cloud":3,"skipped_stored":4}""", MeasurementBatchOut::class.java)
        assertEquals(listOf("m1"), out.measurements.map { it.id })
        assertEquals(3, out.skipped_cloud)
        assertEquals(4, out.skipped_stored)
    }

    @Test fun olderServersPlainArrayDecodesWithNoSkips() {
        val out = gson.fromJson("[$row]", MeasurementBatchOut::class.java)
        assertEquals(listOf("m1"), out.measurements.map { it.id })
        assertEquals(0, out.skipped_cloud)
    }

    @Test fun aReceiptWithoutTheCountReadsAsNoSkips() {
        val out = gson.fromJson("""{"measurements":[]}""", MeasurementBatchOut::class.java)
        assertEquals(0, out.skipped_cloud)
        assertEquals(0, out.skipped_stored)
    }
}
