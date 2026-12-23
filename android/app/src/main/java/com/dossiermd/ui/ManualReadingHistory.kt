package com.dossiermd.ui

import com.dossiermd.data.*
import java.time.Instant

/** Only plot the selected person's matching series in the entered unit; never mix units. */
internal fun manualReadingHistory(rows: List<MeasurementOut>, memberId: String, metric: String,
    unit: String, custom: String?, capturedAt: Instant? = null): List<MeasurementOut> {
    val start = capturedAt?.minusSeconds(30L * 24 * 60 * 60)
    return rows.filter {
        it.member_id == memberId && it.metric_type == metric &&
            (metric != "other" || it.custom_metric == custom)
    }.mapNotNull { measurementForDisplay(it,unit) }.mapNotNull { row -> manualHistoryInstant(row.measured_at)?.let { row to it } }
        .filter { (_, stamp) -> (start == null || !stamp.isBefore(start)) && (capturedAt == null || !stamp.isAfter(capturedAt)) }
        .sortedWith(compareBy<Pair<MeasurementOut, Instant>> { it.second }.thenBy { it.first.id })
        .map { it.first }
}

private fun manualHistoryInstant(value: String): Instant? = runCatching {
    Instant.parse(value)
}.recoverCatching {
    java.time.OffsetDateTime.parse(value).toInstant()
}.recoverCatching {
    // The API's naive timestamp bounds are UTC, rather than the display timezone.
    java.time.LocalDateTime.parse(value).toInstant(java.time.ZoneOffset.UTC)
}.recoverCatching {
    java.time.LocalDate.parse(value).atStartOfDay(java.time.ZoneOffset.UTC).toInstant()
}.getOrNull()
