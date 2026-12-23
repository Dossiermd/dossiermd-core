package com.dossiermd.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.*
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.ValueUnit
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.theme.*

/** Latest values and decorative shapes only: these rows may be max_points-decimated. */
internal data class PersonVitalStory(
    val key: String, val label: String, val value: String, val unit: String,
    val points: List<Double>, val range: Pair<Double?, Double?>, val status: String,
    val tone: Tone, val note: String, val lab: Boolean = false,
    // A lab story's own analyte, so its value and range format the same way.
    val analyte: String? = null,
    // The band the sparkline shades. A measurement shades its delivered band ([range]); the HbA1c
    // story shades one only when every plotted result shares one range (`labTrendRanges`), so the
    // newest report's range never judges an older result.
    val sparkBand: Pair<Double?, Double?>? = range,
    // Where a lab story's [range] came from — the newest result's own `ref_source`, so a suggested
    // range says so. Null for a measurement band.
    val rangeSource: String? = null,
)

/** One reference endpoint as the card shows it: a lab range through the labs formatter under the
 *  result's OWN analyte (the same call that formats the value); a measurement band prints like its
 *  reading (`fmtReadingValue`). */
internal fun storyRangeValue(
    story: PersonVitalStory,
    v: Double,
    locale: String = java.util.Locale.getDefault().toLanguageTag(),
): String = if (story.lab) formatLabValue(story.analyte ?: story.key, v, story.unit, locale) else fmtReadingValue(v)

/** The card's "range a–b" line, or null when there is no range. A lab range ends with
 *  [refSourceSuffix] of its own result's source — " (suggested)" only for our suggestion, like every
 *  other surface that shows a result's range. */
internal fun storyRangeText(
    story: PersonVitalStory,
    locale: String = java.util.Locale.getDefault().toLanguageTag(),
): String? {
    val (low, high) = story.range
    if (low == null && high == null) return null
    val format = { v: Double -> storyRangeValue(story, v, locale) }
    return "${if (story.key == "blood_pressure") "systolic range" else "range"} " +
        "${low?.let(format) ?: "—"}–${high?.let(format) ?: "—"}${refSourceSuffix(story.rangeSource)}"
}

/** Checked values are shown in the signed-in account's display unit ([measurementForAccount]).
 * The band and status are the SERVER-RESOLVED policy covering the latest reading
 * ([policyFor]), projected into that unit; the latest reading is judged on its own canonical
 * values. No policy → no status (values and dated originals stay). [ranges] only order favourites. */
internal fun personVitalStories(
    readings: List<MeasurementOut>, panels: List<LabPanelOut>, ranges: List<MetricRangeOut>?, me: Me? = null,
    // The lines of a dense history ([PersonReadings.days]); null when [readings] holds every reading.
    days: List<MeasurementDailyOut>? = null,
    policyFor: (MeasurementOut) -> SummaryState = { SummaryState.Unavailable() },
): List<PersonVitalStory> {
    val measurementStories = readings.groupBy { measurementComputationKey(it) }.mapNotNull { (key, rows) ->
        val original = rows.maxBy { measuredMillis(it.measured_at) }
        val line = lineDays(rows, days)?.let { bucketTileLine(it, original, accountDisplayUnit(original.metric_type, me)) }
        val latest = measurementForAccount(original, me) ?: return@mapNotNull PersonVitalStory(key, seriesLabel(seriesKeyOf(rows.first())), "—", rows.first().unit.orEmpty(), emptyList(), null to null, "Unit needs review — excluded from calculations", Tone.MUTED, "Latest reading unavailable · ${line?.excluded?.takeIf { it > 0 } ?: rows.count { measurementForComputation(it) == null }} excluded from calculations")
        // Never total a decimated cumulative stream, and never plot incomparable units.
        if (isCumulativeMetric(latest.metric_type, latest.custom_metric)) return@mapNotNull null
        val policy = policyFor(original)
        val band = drawableBand(effectiveRange((policy as? SummaryState.Ready)?.summary?.resolved_range, latest.metric_type, latest.unit))
        val points = line?.values ?: rows.sortedBy { measuredMillis(it.measured_at) }.mapNotNull { measurementForAccount(it, me)?.value }
        // BP is judged as the pair, so its word is the same one the
        // Trends and Recent rows use for a paired verdict (`measurementRowStatus`).
        val (status, tone) = sparkStatus(latest.metric_type, latest.custom_metric, latest.unit, latest.value, latest.value2, original, policy)
        PersonVitalStory(key, prettyMetric(latest.metric_type, latest.custom_metric),
            fmtReadingValue(latest.value) + (latest.value2?.let { "/${fmtReadingValue(it)}" } ?: ""), latest.unit.orEmpty(), points,
            band.low to band.high, measurementRowStatus(latest.metric_type, status), if (policy !is SummaryState.Ready) Tone.MUTED else sparkTone(tone),
            "Latest · ${fmtDateTime(latest.measured_at)}" + ((if (line == null) measurementExclusionNote(rows) else measurementExclusionNote(line.excluded))?.let { " · $it" } ?: ""))
    }.sortedWith(compareByDescending<PersonVitalStory> { story ->
        ranges.orEmpty().any { it.favorite && (if(it.metric_type == "other") "other:${it.custom_metric}" else it.metric_type) == story.key }
    }.thenBy { when(it.key) { "blood_pressure" -> 0; "blood_glucose" -> 1; else -> 2 } })
    val a1c = panels.flatMap { panel -> panel.results.filter { it.analyte.lowercase() in setOf("hba1c", "hemoglobin_a1c") }.map { panel.collected_on to it } }
        .sortedBy { it.first }
    val latestA1c = a1c.lastOrNull()
    val labStory = latestA1c?.let { (date, result) ->
        // The sparkline's points are the results in the newest result's own unit; each keeps its
        // own range, so a band is shaded only when they all share one.
        val plotted = a1c.map { it.second }.filter { it.unit == result.unit && it.value != null }
        val band = labTrendRanges(plotted.map { LabPointRange(it.ref_low, it.ref_high, it.ref_source == "suggested") }).band
        PersonVitalStory("hba1c", "HbA1c", labResultNumber(result), result.unit.orEmpty(),
            plotted.mapNotNull { it.value }, result.ref_low to result.ref_high,
            result.flag.replaceFirstChar { it.uppercase() }, if(result.flag == "normal") Tone.SAGE else Tone.OCHRE,
            "Latest panel · ${fmtDate(date)}", lab = true, analyte = result.analyte, sparkBand = band,
            rangeSource = result.ref_source)
    }
    val ordered = measurementStories.toMutableList()
    if (labStory != null) ordered.add(minOf(1, ordered.size), labStory)
    return ordered.take(3)
}

@Composable
internal fun PersonVitalStories(
    readings: Result<List<MeasurementOut>>?, panels: Result<List<LabPanelOut>>?, ranges: Result<List<MetricRangeOut>>?,
    onOpenMeasurements: () -> Unit, onOpenLabs: () -> Unit,
    onOpenMetric: (String) -> Unit,
    // The signed-in account: stories show checked values in its display unit.
    me: Me? = null,
    // The delivered policy for each story's latest reading.
    repo: com.dossiermd.data.DossierMDRepository? = null,
    familyId: String? = null,
    onRetryReadings: () -> Unit = {},
    onRetryPanels: () -> Unit = {},
    days: List<MeasurementDailyOut>? = null,
) {
    // The stories are drawn as soon as the READINGS resolve; panels and ranges only decorate them
    // (an HbA1c card, a reference band and its status tag) and arrive on their own schedule. Waiting
    // on all three held the blood-pressure story on a skeleton for the whole read deadline whenever
    // the lab-panel read was slow or never answered — the reading was in hand the entire time.
    if (readings == null) {
        repeat(3) { Card(Modifier.fillMaxWidth().height(146.dp)) {} }
        MutedText("Loading vitals…")
        return
    }
    // Read-safe: the failure is shown in the Vitals card below.
    val rows = readings.getOrNull().orEmpty()
    val latestRows = rows.groupBy { measurementComputationKey(it) }.values.mapNotNull { group -> group.maxByOrNull { measuredMillis(it.measured_at) } }
    val policyFor = rememberReadingPolicies(repo, familyId, latestRows)
    // Read-safe: the failure is shown in the Vitals card below.
    val stories = personVitalStories(rows, panels?.getOrNull().orEmpty(), ranges?.getOrNull(), me, days, policyFor)
    // Each read speaks for itself: a story from one never hides that the other failed, and "none
    // yet" needs both to have landed.
    val failed = readings.isFailure || panels?.isFailure == true
    if (stories.isEmpty() || failed) SectionCard("Vitals") {
        ReadFactSection(readings.readFact(), "this person's measurements", onRetryReadings) {}
        if (readings.isFailure) TextButton(onClick = { onOpenMetric("blood_pressure") }) { Text("Open blood pressure chart") }
        ReadFactSection(panels.readFact(), "this person's lab results", onRetryPanels) {}
        if (panels?.isFailure == true) TextButton(onClick = onOpenLabs) { Text("Open lab results") }
        if (stories.isEmpty() && !failed && panels != null) MutedText("No readings or lab results yet.")
    }
    if (stories.any { !it.lab && it.tone == Tone.MUTED && it.status.isBlank() }) {
        MutedText("Targets unavailable. Measurement values are shown without range status.")
    }
    stories.forEach { story ->
        Card(Modifier.fillMaxWidth().clickable {
            if (story.lab) onOpenLabs()
            else onOpenMetric(story.key)
        },
            shape = CardShape, border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                val rangeText = storyRangeText(story)
                if (LocalDensity.current.fontScale >= 1.6f) {
                    Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        Text(story.label, style = MaterialTheme.typography.titleSmall)
                        rangeText?.let { Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                    }
                } else Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(story.label, style = MaterialTheme.typography.titleSmall, modifier = Modifier.weight(1f))
                    rangeText?.let { Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                }
                val valueStyle = TextStyle(fontSize = 27.sp)
                val unitStyle = TextStyle(fontSize = 12.sp)
                if (LocalDensity.current.fontScale >= 1.6f) {
                    Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        ValueUnit(story.value, story.unit, valueStyle, unitStyle = unitStyle)
                        if (story.status.isNotBlank()) StatusTag(story.status, story.tone)
                    }
                } else Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    ValueUnit(story.value, story.unit, valueStyle, modifier = Modifier.weight(1f), unitStyle = unitStyle)
                    if (story.status.isNotBlank()) StatusTag(story.status, story.tone)
                }
                HomeSparkline(story.points, story.tone, band = story.sparkBand)
                Text(story.note, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

/** Preserve custom-series keys and member identity when opening a profile chart. */
internal fun personMetricRoute(memberId: String, metric: String): String =
    "measurements/${android.net.Uri.encode(memberId)}?metric=${android.net.Uri.encode(metric)}"
