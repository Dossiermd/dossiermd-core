package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.theme.Space

/** These are previews of the bounded recent feed, never metric counts or analytics. */
internal fun measurementListPreviews(rows: List<MeasurementOut>): Map<String, MeasurementOut> =
    rows.groupBy(::seriesKeyOf).mapValues { (_, readings) -> readings.maxBy { measuredMillis(it.measured_at) } }

@Composable
internal fun MeasurementMetricList(keys: List<String>, selectedKey: String, memberName: String,
    recent: Result<List<MeasurementOut>>?, onSelect: (String) -> Unit,
    below: (@Composable ColumnScope.() -> Unit)? = null) {
    // Read-safe: the list shows "Recent readings unavailable" below.
    val previews = measurementListPreviews(recent?.getOrNull().orEmpty())
    // Do not reorder when asynchronous previews arrive: LazyColumn preserves its visible key,
    // which otherwise scrolls the selected row above the header without a user scroll.
    val priority = listOf("blood_pressure", "weight", "blood_glucose", "heart_rate", "temperature", "oxygen_saturation")
    val ordered = keys.distinct().sortedBy { priority.indexOf(it).takeIf { index -> index >= 0 } ?: priority.size }
    LazyScreenColumn("Measurements", eyebrow = "Track", intro = memberName, below = below) {
        if (recent?.isFailure == true) item { MutedText("Recent readings unavailable. Select a metric to view its history.") }
        items(ordered, key = { it }) { key ->
            val selected = selectedKey == key
            val reading = previews[key]
            Card(onClick = { onSelect(key) },
                modifier = Modifier.fillMaxWidth().testTag("measurement-metric-$key").semantics { this.selected = selected },
                colors = CardDefaults.cardColors(containerColor = if (selected) MaterialTheme.colorScheme.secondaryContainer else MaterialTheme.colorScheme.background),
                border = null,
                shape = MaterialTheme.shapes.large) {
                Row(Modifier.padding(horizontal = Space.cardPaddingH, vertical = Space.cardPaddingV),
                    horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.Top) {
                    Icon(Icons.Outlined.MonitorHeart, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(24.dp))
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(if (key.startsWith("other:")) key.removePrefix("other:") else metricLabel(key), style = MaterialTheme.typography.titleSmall)
                        if (reading != null) {
                            Text(reading.display(), style = MaterialTheme.typography.bodyMedium)
                            Text("Recorded ${fmtDateTime(reading.measured_at)}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        } else Text("Open to view readings", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
    }
}
