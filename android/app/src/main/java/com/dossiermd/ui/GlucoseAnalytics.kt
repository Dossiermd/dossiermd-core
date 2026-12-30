package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.ui.theme.glucoseBandTone
import com.dossiermd.ui.theme.toneColor

/** The canonical glucose unit: what a card reads in when the account names no other. */
internal const val GLUCOSE_DISPLAY_UNIT = "mmol/L"

/** Half-hour slots: fine enough to show a meal excursion, coarse enough that each still holds several
 *  readings a day. The scope every glucose card reads. */
internal fun glucoseScope(memberId: String, window: MeasurementWindow): SummaryScope =
    summaryScope(memberId, "blood_glucose", null, null, window, agpSlots = SUMMARY_AGP_SLOTS)

private val GLUCOSE_BAND_NAMES = mapOf(
    "very_low" to "Very low", "low" to "Low", "in_range" to "In range", "target" to "In range", "high" to "High", "very_high" to "Very high",
)

internal data class GlucoseBandRow(val label: String, val percent: Double)

/** The literal consensus table in [unit], lowest first; empty when the summary sent no shares. It is
 *  picked by its own unit, never converted from the other one. TWIN: web `ConsensusBands`, iOS `glucoseBandRows`. */
internal fun glucoseBandRows(s: SeriesSummaryOut, unit: String): List<GlucoseBandRow> {
    val table = s.consensus_distributions[unit] ?: return emptyList()
    val shares = table.percentages?.takeIf { it.size == table.bands.size } ?: return emptyList()
    return table.bands.zip(shares) { b, share ->
        val range = when {
            b.lo == null -> "<${fmtReadingValue(b.hi ?: return emptyList())}"
            b.hi == null -> ">${fmtReadingValue(b.lo)}"
            else -> fmtBand(b.lo, b.hi)
        }
        GlucoseBandRow("${GLUCOSE_BAND_NAMES[b.key] ?: b.key.orEmpty()} ($range)", share)
    }
}

/** "Personal target 4–8 mmol/L: 72% in target", or null below five readings or without both edges.
 *  TWIN: web GlucoseAnalyticsBody, iOS `glucoseTargetLine`. */
internal fun glucoseTargetLine(s: SeriesSummaryOut, unit: String): String? {
    val within = s.percentages?.within?.takeIf { s.analytics_tier == "full" } ?: return null
    val band = drawableBand(s.resolved_range)
    if (band.low == null || band.high == null) return null
    val name = s.resolved_range?.label?.takeIf { it.isNotEmpty() } ?: "Target"
    return "$name ${fmtBand(band.low, band.high)} $unit: ${fmt(within, 0)}% in target"
}

private fun fmt(value: Double?, decimals: Int = 1): String =
    value?.let { String.format(java.util.Locale.ROOT, "%.${decimals}f", it) } ?: "—"

/**
 * Time in range, GMI, CV and the daily pattern, all from the server's complete summary: it reads every
 * reading of the window, so a dense sensor trace is never thinned into a different answer. Without a
 * summary the card says so. [unit] is the account's glucose unit. [window] with [onWindow] puts the
 * card's own range chips above the figures; a page that has its own leaves them out.
 * TWIN: web GlucoseAnalyticsBody / iOS GlucoseAnalyticsCard.
 */
@Composable
fun GlucoseAnalyticsCard(
    summaryState: SummaryState,
    unit: String,
    window: TimeRangeSel? = null,
    onWindow: ((TimeRangeSel) -> Unit)? = null,
    onRetry: (() -> Unit)? = null,
) {
    SectionCard(title = "Glucose analytics") {
        if (window != null && onWindow != null) {
            TimeRangeChips(value = window, onChange = onWindow)
            if (!validMeasurementRange(window)) {
                Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                    MutedText("Choose valid measurement dates.")
                }
                return@SectionCard
            }
        }
        val delivered = when (summaryState) {
            is SummaryState.Ready -> summaryState.summary
            is SummaryState.Unavailable -> {
                Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                    MutedText(if (summaryState.pending) "Loading…" else summaryState.message)
                }
                if (!summaryState.pending && onRetry != null) SummaryRetryButton(onRetry)
                return@SectionCard
            }
            is SummaryState.Unsupported -> {
                Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                    MutedText(summaryState.message)
                }
                return@SectionCard
            }
        }
        val s = summaryForDisplay(delivered, unit)
        if (s == null) {
            Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                MutedText(SUMMARY_UNAVAILABLE)
            }
            return@SectionCard
        }
        val excluded = summaryExclusionNote(s)
        if (s.n == 0) {
            if (excluded == null) MutedText("No glucose readings in this range.")
            else {
                MutedText(SUMMARY_UNAVAILABLE)
                MutedText(excluded)
            }
            return@SectionCard
        }
        excluded?.let { MutedText(it) }
        GlucoseFigures(s, unit)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun GlucoseFigures(s: SeriesSummaryOut, unit: String) {
    val sparse = s.analytics_tier != "full"
    val estimates = s.glucose_estimates.takeUnless { sparse }
    val rows = if (sparse) emptyList() else glucoseBandRows(s, unit)
    if (rows.isNotEmpty()) {
        // Band fills from tokens. Clay at both ends, ochre either side of target, sage in range:
        // the bar is stacked in value order, so position says which side of target a band is on and
        // the tone says only how far from it. Every band is labelled with its range as well.
        Row(Modifier.fillMaxWidth().height(24.dp).clip(RoundedCornerShape(6.dp))) {
            rows.forEachIndexed { i, band ->
                if (band.percent > 0) Box(
                    Modifier.weight(band.percent.toFloat()).fillMaxHeight().background(toneColor(glucoseBandTone(i))),
                )
            }
        }
        Spacer(Modifier.height(6.dp))
        MutedText(listOfNotNull(SUMMARY_CONSENSUS_BANDS, summaryMethodLabel(s.consensus_distributions[unit]?.range_method)).joinToString(" · "))
        Spacer(Modifier.height(10.dp))
        rows.forEachIndexed { i, band ->
            Row(Modifier.fillMaxWidth().padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(12.dp).clip(RoundedCornerShape(3.dp)).background(toneColor(glucoseBandTone(i))))
                Spacer(Modifier.width(8.dp))
                Text(band.label, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                Text("${fmt(band.percent)}%", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            }
        }
        Spacer(Modifier.height(14.dp))
    }
    glucoseTargetLine(s, unit)?.let {
        Text(it, style = MaterialTheme.typography.bodyMedium)
        summaryMethodLabel(s.range_method)?.let { method -> MutedText(method) }
        Spacer(Modifier.height(14.dp))
    }

    FlowRow(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        StatTile("Average", "${fmt(s.mean)} $unit", Modifier.widthIn(min = 104.dp))
        StatTile("Min", fmt(s.min), Modifier.widthIn(min = 92.dp))
        StatTile("Max", fmt(s.max), Modifier.widthIn(min = 92.dp))
        estimates?.gmi_percent?.let { StatTile("GMI (est. A1c)", "${fmt(it)}%", Modifier.widthIn(min = 104.dp)) }
        estimates?.cv_population_percent?.let { StatTile("CV (aim <36%)", "${fmt(it)}%", Modifier.widthIn(min = 104.dp)) }
        StatTile("Readings", groupThousands(s.n.toString()), Modifier.widthIn(min = 92.dp))
    }
    if (sparse) MutedText(SUMMARY_SPARSE)
    Spacer(Modifier.height(14.dp))

    // The day overlay: the readable view of a dense sensor trace, and the one that shows the daily
    // pattern a chronological line hides.
    val target = drawableBand(s.resolved_range)
    AgpChart(profile = agpSlotsFromSummary(s.profile), unit = unit, low = target.low, high = target.high)

    MedicalDisclaimer(
        (if (estimates != null) "$SUMMARY_ESTIMATE. " else "") +
            "Informational only, not medical advice or a diagnosis.",
    )
}

@Composable
private fun StatTile(label: String, value: String, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(8.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant)
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(2.dp))
        Text(
            text = value,
            fontSize = 16.sp,
            fontWeight = FontWeight.SemiBold,
            color = MaterialTheme.colorScheme.onSurface,
        )
    }
}
