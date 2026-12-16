package com.dossiermd.ui

import com.dossiermd.data.ApiService
import com.dossiermd.data.MeasurementOut
import java.time.Instant
import kotlinx.coroutines.withTimeout

/** Complete, bounded seven-day window; never turn a truncated first page into "no recent data". */
internal suspend fun readHealthContext(api: ApiService, family: String, member: String, now: Instant): List<MeasurementOut> = withTimeout(20_000) {
    val startAt = now.minusSeconds(7 * 24 * 60 * 60)
    val start = startAt.toString()
    val measurementBounds = measurementRequestBounds(start = start, end = now.toString())
    val result = mutableListOf<MeasurementOut>()
    var offset = 0
    do {
        val page = api.measurements(family, member, start = measurementBounds.start, end = measurementBounds.end, limit = 500, offset = offset, tz = measurementBounds.tz)
        result.addAll(page.filter { row ->
            val at = runCatching { Instant.parse(row.measured_at) }.getOrNull()
            row.member_id == member && at != null && !at.isBefore(startAt) && at.isBefore(now)
        })
        offset += page.size
    } while (page.size == 500)
    result
}

internal fun healthContextMetric(label: String): String? = when (label.lowercase(java.util.Locale.ROOT)) {
        "blood pressure" -> "blood_pressure"
        "heart rate" -> "heart_rate"
        "weight" -> "weight"
        "steps" -> "steps"
        "resting heart rate" -> "other:resting_heart_rate"
        "sleep", "sleep session" -> "other:sleep"
        "blood glucose" -> "blood_glucose"
        "oxygen saturation" -> "oxygen_saturation"
        "body temperature" -> "temperature"
        else -> null
    }

internal fun latestHealthReading(label: String, readings: List<MeasurementOut>, member: String?, sourceId: String?): MeasurementOut? {
    if (member == null || sourceId == null) return null
    val metric = healthContextMetric(label) ?: return null
    return readings.asSequence().filter { it.member_id == member && it.source_id == sourceId }
        .filter { (if (it.metric_type == "other") "other:${it.custom_metric}" else it.metric_type) == metric }
        .mapNotNull { row -> runCatching { Instant.parse(row.measured_at) }.getOrNull()?.let { row to it } }
        .maxByOrNull { it.second }?.first
}
