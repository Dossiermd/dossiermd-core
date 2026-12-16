package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import org.junit.Assert.*
import org.junit.Test

/** TWIN: MeasurementReadTests.swift / web measurementRead.test.ts. Native owner gate. */
class MeasurementReadTest {
    @Test fun gson_reading_without_source_keeps_canonical_values_and_metadata() {
        // Gson bypasses Kotlin defaults. copy() on this object used to throw for source.
        val gson = com.google.gson.Gson()
        val m = gson.fromJson("""{"id":"r","member_id":"p","metric_type":"blood_glucose","measured_at":"2026-10-16T08:15:00Z","value":90.091,"unit":"mg/dL","notes":"seated","source_id":"device-1","source_label":"Meter","source_app":"Companion","original_unit":"MG/DL","canonical_value":5,"canonical_unit":"mmol/L","canonical_status":"ready","canonical_version":1}""", MeasurementOut::class.java)
        assertNull(m.source)
        assertEquals("", sourceLabel(m.source, m.source_label, m.source_app))
        assertEquals("", sourceLabel("", "Meter", "Companion"))
        assertFalse(isUserEntered(m.source))
        val checked = measurementForComputation(m)!!
        assertEquals(5.0, checked.value, 0.0)
        assertEquals("", checked.source)
        assertFalse(isUserEntered(checked.source))
        assertEquals(listOf("r", "p", "seated", "device-1", "Meter", "Companion", "MG/DL"),
            listOf(checked.id, checked.member_id, checked.notes, checked.source_id, checked.source_label, checked.source_app, checked.original_unit))
        assertEquals(90.091, measurementForDisplay(m, "mg/dL")!!.value, 1e-10)
        assertEquals(90.091, m.value, 0.0)
        assertNull(m.source)
        val custom = gson.fromJson("""{"id":"c","member_id":"p","metric_type":"other","custom_metric":"hydration","measured_at":"2026-10-16T08:15:00Z","value":500,"unit":"ml","canonical_status":"custom","canonical_version":1}""", MeasurementOut::class.java)
        assertEquals(500.0, measurementForComputation(custom)!!.value, 0.0)
        assertEquals("ml", measurementForDisplay(custom, "ml")!!.unit)
    }

    private fun reading() = MeasurementOut(id="r", member_id="p", metric_type="blood_glucose",
        measured_at="2026-10-16T08:15:00Z", value=90.091, unit="mg/dL",
        canonical_value=5.0, canonical_unit="mmol/L", canonical_status="ready", canonical_version=1)

    @Test fun uses_canonical_fields_once_and_preserves_entered_observation() {
        val m = reading()
        assertEquals(5.0, measurementForComputation(m)!!.value, 0.0)
        assertEquals(90.091, measurementForDisplay(m,"mg/dL")!!.value, 1e-10)
        assertEquals(90.091,m.value,0.0)
        assertEquals("mg/dL",m.unit)
        for (bad in listOf(m.copy(canonical_status="unconvertible"),m.copy(canonical_version=99),
            m.copy(canonical_status=null),m.copy(canonical_value=null),m.copy(canonical_unit=null),
            m.copy(canonical_status="future"),m.copy(canonical_value=Double.NaN))) assertNull(measurementForComputation(bad))
        assertEquals("Unit needs review — excluded from calculations",measurementReviewLabel("unconvertible"))
        assertNull(measurementReviewLabel("ready"))
    }
    @Test fun paired_offset_unitless_and_custom_scales() {
        val bp=reading().copy(metric_type="blood_pressure",value=16.0,value2=10.0,unit="kPa",
            canonical_value=120.00992,canonical_value2=75.0062,canonical_unit="mmHg")
        val checked=measurementForComputation(bp)!!
        assertEquals(120.00992,checked.value,0.0); assertEquals(75.0062,checked.value2!!,0.0)
        assertNull(measurementForComputation(bp.copy(canonical_value2=null)))
        assertNull(measurementForComputation(bp.copy(value2=null,canonical_value2=null)))
        val temp=reading().copy(metric_type="temperature",value=98.6,unit="°F",canonical_value=37.0,canonical_unit="°C")
        assertEquals(98.6,measurementForDisplay(temp,"°F")!!.value,1e-10)
        assertEquals(195.4,metricValueOrNull("temperature",73.0,"°C","°F","total",2.0)!!,1e-10)
        assertEquals(2.0,measurementForComputation(reading().copy(metric_type="inr",canonical_value=2.0,canonical_unit=""))!!.value,0.0)
        val custom=reading().copy(metric_type="other",custom_metric="hydration",value=500.0,unit="ml",
            canonical_value=null,canonical_unit=null,canonical_status="custom")
        assertEquals(500.0,measurementForComputation(custom)!!.value,0.0)
        assertNull(measurementForDisplay(custom,"l"))
        assertNotEquals(measurementComputationKey(custom),measurementComputationKey(custom.copy(unit="l")))
        assertNotNull(measurementForComputation(custom.copy(unit="")))
        assertNull(measurementForComputation(custom.copy(canonical_version=null)))
    }
    @Test fun supplied_registry_coefficients_drive_checked_conversion() {
        val registry=MEASUREMENT_REGISTRY_V1.toMutableMap()
        val d=registry.getValue("blood_glucose")
        registry["blood_glucose"]=d.copy(scale_offset=d.scale_offset + ("mg/dL" to com.dossiermd.data.AffineUnitOut(0.05,0.0)))
        assertEquals(100.0,measurementForDisplay(reading(),"mg/dL",registry)!!.value,1e-10)
        assertNull(measurementForDisplay(reading().copy(canonical_version=99),"mg/dL",registry))
    }
    @Test fun missing_or_invalid_snapshot_coefficients_are_rejected() {
        val d=MEASUREMENT_REGISTRY_V1.getValue("blood_glucose")
        for (factor in listOf<com.dossiermd.data.AffineUnitOut?>(null,com.dossiermd.data.AffineUnitOut(0.0,0.0),com.dossiermd.data.AffineUnitOut(-1.0,0.0),com.dossiermd.data.AffineUnitOut(Double.NaN,0.0),com.dossiermd.data.AffineUnitOut(1.0,Double.POSITIVE_INFINITY))) {
            val map=d.scale_offset.toMutableMap(); if(factor == null) map.remove("mg/dL") else map["mg/dL"]=factor
            val registry=MEASUREMENT_REGISTRY_V1 + ("blood_glucose" to d.copy(scale_offset=map))
            assertNull(measurementForDisplay(reading(),"mg/dL",registry))
        }
    }

}
