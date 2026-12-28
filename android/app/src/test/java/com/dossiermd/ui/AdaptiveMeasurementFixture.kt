package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.google.gson.Gson

/** Faithful five raw BP observations and five matching exact hour buckets, plus metric previews.
 *  Each bucket's `count` stands for a DENSE hour (300 readings, the five values as their means):
 *  a 90-day window holding at most RAW_PROMOTE_MAX_READINGS readings is re-read raw (sparse spec
 *  1c), and these screens are about the bucketed hero. Promotion has its own test in
 *  MeasurementsRedesignTest. */
internal fun FakeApi.withAdaptiveMeasurementFixture(
    /** The day of the newest reading; the other four run back from it, one a day. A suite that pins
     *  the screen's clock keeps the default. One that renders the real app, which reads the real
     *  clock, passes a recent day: the bucketed hero only exists while the readings are inside the
     *  default 90-day window, and fixed September dates left it on 2026-12-04. */
    lastDay: java.time.LocalDate = java.time.LocalDate.of(2026, 9, 8),
): FakeApi = apply {
    fun day(back: Long) = lastDay.minusDays(back).toString()
    val base="families/$FAMILY_ID"
    val gson=Gson()
    val bp=listOf(
        MeasurementOut("bp-early","mem-1","blood_pressure","mmHg","${day(4)}T08:00:00Z",129.0,81.0,source="device"),
        MeasurementOut("bp-mid","mem-1","blood_pressure","mmHg","${day(3)}T08:00:00Z",134.0,86.0,source="device"),
        MeasurementOut("bp-later","mem-1","blood_pressure","mmHg","${day(2)}T08:00:00Z",127.0,80.0,source="device"),
        MeasurementOut("bp-old","mem-1","blood_pressure","mmHg","${day(1)}T08:00:00Z",131.0,84.0,source="device",source_label="OMRON"),
        MeasurementOut("bp-new","mem-1","blood_pressure","mmHg","${day(0)}T07:05:00Z",128.0,82.0,source="voice"))
    val weight=MeasurementOut("weight","mem-1","weight","kg","${day(1)}T07:00:00Z",78.4,source="device")
        on("$base/members",gson.toJson(listOf(MemberDto("mem-1","Robert Wilson",is_self=true,sex="male",birth_year=1963))))
        on("$base/measurements",canonicalReadingsJson(gson.toJson(bp + weight + listOf(
            MeasurementOut("glucose","mem-1","blood_glucose","mmol/L","${day(2)}T08:00:00Z",5.8),
            MeasurementOut("hr","mem-1","heart_rate","bpm","${day(2)}T08:00:00Z",62.0),
            MeasurementOut("temp","mem-1","temperature","°C","${day(3)}T08:00:00Z",37.1),
            MeasurementOut("spo","mem-1","oxygen_saturation","%","${day(4)}T08:00:00Z",97.0)))))
        onQuery("$base/measurements",mapOf("metric_type" to "blood_pressure"),canonicalReadingsJson(gson.toJson(bp)))
        onQuery("$base/measurements",mapOf("metric_type" to "weight"),canonicalReadingsJson(gson.toJson(listOf(weight))))
        on("$base/metric-ranges", """[{"id":"bp-band","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","low":110,"high":135,"value2_low":70,"value2_high":85}]""")
        // The band reaches the screen as the summary's SERVER-RESOLVED policy.
        onSummaryPolicies(FAMILY_ID, readings = bp) { _, metric -> if (metric == "blood_pressure") testDelivered("mmHg", 110.0, 135.0, 70.0, 85.0, label = "Personal target") else null }
        val buckets=bp.map { reading -> mapOf("member_id" to "mem-1", "metric_type" to "blood_pressure",
            "day" to reading.measured_at.substringBefore("T"), "grain" to "hour", "hour" to reading.measured_at.substring(11,13).toInt(),
            "count" to 300, "mean" to reading.value, "min" to reading.value, "max" to reading.value,
            "first" to reading.value, "last" to reading.value, "total" to reading.value * 300, "unit" to "mmHg", "sources" to listOf(reading.source), "value2_mean" to reading.value2) }
        on("$base/measurements/daily",gson.toJson(mapOf("coverage" to mapOf("complete" to true,"rebuilding" to false,"truncated" to false),"days" to buckets)))
        onQuery("$base/measurements/daily",mapOf("metric_type" to "weight"),"""{"coverage":{"complete":true},"days":[]}""")
}
