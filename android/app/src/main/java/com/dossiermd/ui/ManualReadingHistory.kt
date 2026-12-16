package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.material3.TextButton
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.ui.theme.Tone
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

@Composable
internal fun ManualReadingHistory(repo: DossierMDRepository, familyId: String, memberId: String,
    metric: String, unit: String, custom: String?, capturedAt: Instant) {
    key(repo, familyId, memberId, metric, unit, custom, capturedAt) {
        var retry by remember { mutableIntStateOf(0) }
        val end = capturedAt.toString()
        val start = capturedAt.minusSeconds(30L * 24 * 60 * 60).toString()
        val history by load(listOf(retry, displayZone().id)) {
            measurementRequestBounds(start = start, end = end, tz = null).let { measurementBounds -> repo.api.measurements(familyId, memberId = memberId, metricType = metric, start = measurementBounds.start, end = measurementBounds.end, limit = 30, tz = measurementBounds.tz) }
        }
        when {
            history == null -> MutedText("Loading recent readings…")
            history?.isFailure == true -> {
                MutedText("Recent readings unavailable. You can still save this reading.")
                TextButton(onClick = { retry++ }) { Text("Retry recent readings") }
            }
            else -> {
                val rows = manualReadingHistory(history!!.getOrThrow(), memberId, metric, unit, custom, capturedAt)
                if (rows.isEmpty()) MutedText("No recent readings in this unit.") else {
                    MutedText("Last 30 days · ${rows.size} recent ${if (rows.size == 1) "reading" else "readings"} · $unit")
                    if (metric == "blood_pressure") MutedText("Systolic history")
                    HomeSparkline(rows.map { it.value }, Tone.TEAL, Modifier.fillMaxWidth().height(48.dp)
                        .semantics { contentDescription = "Recent ${prettyMetric(metric, custom)} readings, ${rows.size} recorded values in $unit. Latest ${rows.last().display()}." })
                }
            }
        }
    }
}
