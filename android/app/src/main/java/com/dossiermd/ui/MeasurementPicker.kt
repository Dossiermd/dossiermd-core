package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Air
import androidx.compose.material.icons.automirrored.outlined.DirectionsRun
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material.icons.outlined.MonitorWeight
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.WaterDrop
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.theme.ControlShape
import java.time.LocalDate

// Choosing what a reading measures: three shortcut tiles and the searchable list behind "All".
// TWIN: web src/lib/measurementPicker.ts ↔ iOS UI/MeasurementPicker.swift — same groups, order,
// search words and shortcut rule.

/** The list's groups, in order. Each of [METRIC_OPTIONS] is in exactly one. */
internal val METRIC_GROUPS: List<Pair<String, List<String>>> = listOf(
    "Heart and circulation" to listOf("blood_pressure", "heart_rate", "resting_heart_rate", "hrv", "hrv_sdnn"),
    "Body" to listOf("weight", "height", "waist", "hip", "temperature"),
    "Breathing and fitness" to listOf("oxygen_saturation", "respiratory_rate", "peak_flow", "vo2max"),
    "Blood tests" to listOf("blood_glucose", "inr"),
    "Activity and habits" to listOf("steps", "calories_burned", "active_calories", "screen_time", "alcohol_units", "cigarettes"),
)

internal const val OWN_MEASUREMENTS = "Your own"
internal const val NEW_OWN_MEASUREMENT = "Add your own measurement"

/** Other words people search with. */
internal val METRIC_KEYWORDS: Map<String, List<String>> = mapOf(
    "blood_pressure" to listOf("bp", "systolic", "diastolic"),
    "heart_rate" to listOf("pulse", "hr"),
    "resting_heart_rate" to listOf("pulse", "rhr"),
    "hrv" to listOf("heart rate variability"),
    "hrv_sdnn" to listOf("heart rate variability"),
    "blood_glucose" to listOf("sugar", "blood sugar"),
    "temperature" to listOf("fever"),
    "oxygen_saturation" to listOf("spo2", "o2"),
    "respiratory_rate" to listOf("breathing rate"),
    "inr" to listOf("clotting", "warfarin"),
    "alcohol_units" to listOf("drinks"),
    "cigarettes" to listOf("smoking"),
    "other" to listOf("other", "custom"),
)

private val DEFAULT_SHORTCUTS = listOf("blood_pressure", "weight", "blood_glucose")
private const val SHORTCUTS = 3

/** What the person measured lately, and the newest reading of every series over ten years, so an old
 *  series of their own is still listed. A read that fails leaves out only its own part. */
internal suspend fun pickerReadings(api: com.dossiermd.data.ApiService, familyId: String, memberId: String): List<MeasurementOut> {
    suspend fun orNone(read: suspend () -> List<MeasurementOut>) = try {
        read()
    } catch (e: kotlinx.coroutines.CancellationException) {
        throw e
    } catch (_: Exception) {
        emptyList()
    }
    return (orNone { api.measurementIndex(familyId, memberId).readings } + orNone { api.latestMeasurements(familyId, memberId, SERIES_DAYS) })
        .distinctBy { it.id }
}

private const val SERIES_DAYS = 3650

/** The series the person enters themselves, newest first: a synced step count never takes a shortcut. */
internal fun recentTypedSeries(readings: List<MeasurementOut>): List<String> {
    val listed = METRIC_GROUPS.flatMapTo(mutableSetOf()) { it.second }
    return readings.filter { it.source in DAY_TOTAL_TYPED_SOURCES }
        .filter { it.metric_type in listed || (it.metric_type == "other" && !it.custom_metric.isNullOrBlank()) }
        .sortedByDescending { measuredMillis(it.measured_at) }
        .map(::seriesKeyOf).distinct()
}

/** The three shortcut tiles. The series the page [opened] on comes first and no tile moves when one
 *  is tapped; a series [picked] from the list that has no tile takes the last one. */
internal fun shortcutSeries(opened: String, picked: String, recent: List<String>): List<String> {
    val tiles = (listOf(opened) + recent + DEFAULT_SHORTCUTS).distinct().take(SHORTCUTS)
    return if (picked in tiles) tiles else tiles.dropLast(1) + picked
}

/** The list: recent series first, then every metric by group, then the person's own series. */
internal fun measurementSections(recent: List<String> = emptyList(), own: List<String> = emptyList(), other: String = NEW_OWN_MEASUREMENT): List<PickerSection> {
    fun option(series: String) = series to seriesName(series)
    return listOfNotNull(
        recent.take(4).takeIf { it.isNotEmpty() }?.let { PickerSection("Recent", it.map(::option)) },
    ) + METRIC_GROUPS.map { (title, metrics) -> PickerSection(title, metrics.map(::option)) } +
        PickerSection(OWN_MEASUREMENTS, own.map { option("other:$it") } + ("other" to other))
}

internal fun seriesName(series: String): String =
    prettyMetric(readingSeriesMetric(series), readingSeriesCustom(series).ifBlank { null })

/** Each series' newest reading and its day, shown beside its name. A metric that is a daily total has
 *  none: one reading is not the day's figure. */
internal fun latestReadingHints(
    readings: List<MeasurementOut>, me: com.dossiermd.data.Me?, today: LocalDate,
): Map<String, String> = readings.groupBy(::seriesKeyOf).mapNotNull { (series, rows) ->
    val newest = rows.maxBy { measuredMillis(it.measured_at) }
    val shown = if (isCumulativeMetric(newest.metric_type, newest.custom_metric)) null else measurementForAccount(newest, me)
    shown?.let {
        val day = localDayOf(newest.measured_at, displayZone())
        val label = if (day >= today.minusDays(1)) latestDayLabel(day.toString(), today)
            else fmtShortDay(day.toString(), nowMs = today.atStartOfDay(displayZone()).toInstant().toEpochMilli())
        series to "${it.display()} · $label"
    }
}.toMap()

private fun seriesIcon(series: String): ImageVector = when (METRIC_GROUPS.indexOfFirst { series in it.second }) {
    0 -> Icons.Outlined.MonitorHeart
    1 -> Icons.Outlined.MonitorWeight
    2 -> Icons.Outlined.Air
    3 -> Icons.Outlined.WaterDrop
    4 -> Icons.AutoMirrored.Outlined.DirectionsRun
    else -> Icons.Outlined.Edit
}

/**
 * What the reading measures: three tiles and "All", which opens the searchable list.
 *
 * [readings] is null until the person's recent readings have arrived. Until then the two later tiles
 * are blank, so none changes under a finger. [onCreate] starts a new series with the typed name.
 */
@Composable
internal fun MeasurementPicker(
    opened: String,
    picked: String,
    readings: List<MeasurementOut>?,
    me: com.dossiermd.data.Me?,
    today: LocalDate,
    enabled: Boolean,
    onPick: (String) -> Unit,
    onCreate: (String) -> Unit,
) {
    var listOpen by remember { mutableStateOf(false) }
    val recent = remember(readings) { recentTypedSeries(readings.orEmpty()) }
    val tiles = if (readings == null) listOf(picked, null, null) else shortcutSeries(opened, picked, recent)
    val slots: List<@Composable RowScope.() -> Unit> = tiles.map<String?, @Composable RowScope.() -> Unit> { series ->
        { ShortcutTile(series?.let(::seriesName), series?.let(::seriesIcon), selected = series == picked, enabled = enabled && series != null) { series?.let(onPick) } }
    } + { ShortcutTile("All", Icons.Outlined.Search, selected = null, enabled = enabled, label = "All measurements") { listOpen = true } }
    Column(Modifier.fillMaxWidth().selectableGroup(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        // Two rows of two once enlarged text no longer fits a quarter of the width.
        slots.chunked(if (LocalDensity.current.fontScale > 1.3f) 2 else 4).forEach { row ->
            Row(Modifier.fillMaxWidth().height(IntrinsicSize.Max), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                row.forEach { slot -> slot() }
            }
        }
    }
    if (listOpen) {
        val own = remember(readings) { customMetricNames(readings.orEmpty()) }
        SearchPickerSheet(
            title = "What did you measure?",
            searchLabel = "Search measurements",
            sections = measurementSections(recent, own),
            value = picked,
            keywords = METRIC_KEYWORDS,
            hints = latestReadingHints(readings.orEmpty(), me, today),
            createLabel = { "Add “$it” as your own measurement" },
            onCreate = { onCreate(it); listOpen = false },
            onPick = { onPick(it); listOpen = false },
            onDismiss = { listOpen = false },
        )
    }
}

/** The same list as a form field, for a reminder or a spoken entry. */
@Composable
internal fun MetricPickerField(label: String, metric: String, enabled: Boolean, onPick: (String) -> Unit) =
    SearchablePickerField(label, metric, metricFieldSections(metric), onPick, enabled = enabled, keywords = METRIC_KEYWORDS)

/** A reminder made on the web can be for a [metric] the phones don't list (BMI): it keeps its name. */
internal fun metricFieldSections(metric: String): List<PickerSection> {
    val sections = measurementSections(other = "Other")
    if (metric.isBlank() || sections.any { s -> s.options.any { it.first == metric } }) return sections
    return listOf(PickerSection("Chosen now", listOf(metric to prettyMetric(metric, null)))) + sections
}

/** [selected] null is a button; otherwise the tile is one choice of the group. */
@Composable
private fun RowScope.ShortcutTile(
    text: String?, icon: ImageVector?, selected: Boolean?, enabled: Boolean, label: String? = null, onClick: () -> Unit,
) {
    val scheme = MaterialTheme.colorScheme
    val on = selected == true
    Column(
        Modifier.weight(1f).fillMaxHeight().heightIn(min = 80.dp)
            .clip(ControlShape)
            .background(if (on) scheme.secondaryContainer else scheme.surfaceVariant)
            .then(if (on) Modifier.border(1.5.dp, scheme.primary, ControlShape) else Modifier)
            .then(
                when {
                    text == null -> Modifier
                    selected == null -> Modifier.clickable(enabled = enabled, role = Role.Button, onClick = onClick)
                    else -> Modifier.selectable(selected = on, enabled = enabled, role = Role.RadioButton, onClick = onClick)
                },
            )
            .then(if (label != null) Modifier.semantics { contentDescription = label } else Modifier)
            .alpha(if (enabled || text == null) 1f else 0.38f)
            .padding(horizontal = 6.dp, vertical = 10.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(5.dp, Alignment.CenterVertically),
    ) {
        if (icon != null) Icon(icon, contentDescription = null, tint = if (on) scheme.primary else scheme.onSurfaceVariant)
        if (text != null) Text(
            text,
            style = MaterialTheme.typography.labelMedium,
            fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
            color = scheme.onSurface,
            textAlign = TextAlign.Center,
        )
    }
}
