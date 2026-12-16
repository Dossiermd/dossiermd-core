package com.dossiermd.data

import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

class MeasurementReferenceTest {
    @Test fun referenceKeepsEmptyUnitAndUnknownVersion() {
        val json = """{"registry_version":999,"metrics":{"inr":{"canonical_unit":"","dimension":"ratio","allowed_units":[""],"aliases":{"":""},"scale_offset":{"":{"scale":1,"offset":0}},"bounds":null}},"urgent_resources":{"version":1,"country":"GB","emergency_action":"call 999 or 112","fallback_emergency_action":"call your local emergency number"}}"""
        val out = Gson().fromJson(json, MeasurementReferenceOut::class.java)
        assertEquals(999, out.registry_version)
        assertEquals("", out.metrics["inr"]!!.canonical_unit)
    }
    @Test fun receiptKeepsTypedDetailsAndDefaultsOlderServers() {
        val gson = Gson()
        val old = gson.fromJson("""{"measurements":[]}""", MeasurementBatchOut::class.java)
        assertEquals(0, old.skipped_invalid)
        assertTrue(old.rejected.isEmpty())
        val out = gson.fromJson("""{"measurements":[],"skipped_invalid":1,"rejected":[{"index":2,"detail":{"code":"measurement_value_out_of_bounds","metric_type":"blood_pressure","field":"value2","entered_unit":"kPa","allowed_units":["mmHg","kPa"],"min":1.3,"max":29.3}}]}""", MeasurementBatchOut::class.java)
        assertEquals("kPa", out.rejected.single().detail.entered_unit)
        assertEquals("value2", out.rejected.single().detail.field)
        assertEquals(29.3, out.rejected.single().detail.max!!, 1e-12)
    }
}
