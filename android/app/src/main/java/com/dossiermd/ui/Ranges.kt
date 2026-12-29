package com.dossiermd.ui

import androidx.compose.foundation.layout.Row
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.MetricRangeUpsert
import com.dossiermd.data.ResolvedRangeOut
import com.dossiermd.ui.design.TextButton

/**
 * User-owned reference ranges: ranges are the person's own choice. The product only SUGGESTS (a
 * general adult reference or a condition-based one); a reading is compared with a range the
 * person set or explicitly accepted. This object is the ONE Android home of the copy — byte-
 * identical with the web `RangeCopy` and iOS `RangeCopy` twins (pinned by `ranges.test.ts` ↔
 * `TwinLogicTest.kt`/`RangeEditorSuggestionTest.kt` ↔ `TwinLogicTests.swift`).
 * Never "Normal", "In band" or "Abnormal".
 */
object RangeCopy {
    const val CHOOSE_RANGE = "Choose a range"
    const val USE_SUGGESTED = "Use suggested range"
    const val REMOVE_RANGE = "Remove my range"
    const val SOURCE_GENERAL = "General adult reference"
    const val SOURCE_CONDITION = "Based on a condition in this person's record"
    const val FIELD_BLANK_NOTE = "Leave a field blank for no limit on that side."
    const val WITHIN = "Within your range"
    const val ABOVE = "Above your range"
    const val BELOW = "Below your range"
    const val REMOVE_CONFIRM_TITLE = "Remove your range?"
    const val REMOVE_CONFIRM_BODY = "Readings will no longer be compared with a range until you choose one again."
    const val KEEP_RANGE = "Keep it"
    const val REMOVE_FAILED = "Could not remove the range. Try again."
    /** The log dialog's capture line when the series has no range of the person's own
     *  (`copy.no_range_yet` in tests/fixtures/lab_reference_ranges_v1.json). */
    const val NO_RANGE_YET = "No range set yet"

    /** `Suggested: {band} {unit} — {source}. …` — [band] is the band formatter's output. */
    fun suggestionNote(band: String, unit: String?, source: String): String =
        "Suggested: $band${unit?.takeIf { it.isNotBlank() }?.let { " $it" }.orEmpty()} — $source. " +
            "This is general information, not medical advice. Use the range your clinician gave you if you have one."
}

/** The one verdict word behind every measurement status chip: server verdict `low`/`high`/other
 *  (normal) → Below/Above/Within your range. Twin: web `rangeVerdictLabel`, iOS `rangeVerdictWord`. */
fun rangeVerdictWord(verdict: String): String = when (verdict) {
    "low" -> RangeCopy.BELOW
    "high" -> RangeCopy.ABOVE
    else -> RangeCopy.WITHIN
}

/** Where a suggestion came from, by the delivered label. */
fun suggestionSource(suggested: ResolvedRangeOut): String =
    if (suggested.label == "Condition-based target") RangeCopy.SOURCE_CONDITION else RangeCopy.SOURCE_GENERAL

/** One pair of edges as text: "3.9–7.8" for both, "≥ 3.9" / "≤ 7.8" for one edge, null for none. */
private fun suggestionEdges(lo: Double?, hi: Double?): String? = when {
    lo != null && hi != null -> "${fmtReadingValue(lo)}–${fmtReadingValue(hi)}"
    lo != null -> "≥ ${fmtReadingValue(lo)}"
    hi != null -> "≤ ${fmtReadingValue(hi)}"
    else -> null
}

/**
 * The suggested band as text ("90–120/60–80"): shown whenever at least one edge is suggested, so a
 * one-sided suggestion (the person set one side already) is named too - "≥ 3.9" / "≤ 7.8". A blood
 * pressure suggestion carries the diastolic pair after a slash ("—" when only the diastolic is suggested).
 */
fun suggestionBandText(suggested: ResolvedRangeOut?): String? {
    val b = drawableBand(suggested)
    return bandText(b.low, b.high, b.value2Low, b.value2High)
}

/**
 * The person card's range caption: any available edge is named ("Range ≤ 10 mmol/L · your range"), not
 * only a complete pair. Null when there is no edge at all (the caller says "No reference range").
 * Twin: web MeasurementsPage `Your range {band}`.
 */
internal fun personRangeCaption(resolved: ResolvedRangeOut?, unit: String?, personal: Boolean): String? =
    suggestionBandText(resolved)?.let { band ->
        "Range $band${unit?.let { " $it" } ?: ""}" + (if (personal) " · your range" else "")
    }

/** The edges as band text ("90–120/60–80"); also names the built-in band the empty editor falls back to. */
internal fun bandText(low: Double?, high: Double?, low2: Double?, high2: Double?): String? {
    val sys = suggestionEdges(low, high)
    val dia = suggestionEdges(low2, high2)
    if (sys == null && dia == null) return null
    return if (dia == null) sys else "${sys ?: "—"}/$dia"
}

/** Does the suggestion offer anything the person has not set? Gates the "Choose a range" entry
 *  point (it shows whenever a component the person has not set has a suggestion). */
fun hasRangeSuggestion(suggested: ResolvedRangeOut?): Boolean {
    val b = drawableBand(suggested)
    return b.low != null || b.high != null || b.value2Low != null || b.value2High != null
}

/**
 * Whether a single-entry log dialog offers "Choose a range": the policy was
 * [delivered] AND its resolved range — which holds ONLY the person's own bounds — has no bound or
 * target on either component. A favourite-only row has none, so it is offered too.
 * TWIN: web `lib/ranges.ts offersRangeChoice` ↔ iOS `UI/Metrics.swift offersRangeChoice`; vectors
 * `offers_range_choice` in tests/fixtures/lab_reference_ranges_v1.json.
 */
fun offersRangeChoice(delivered: Boolean, resolved: ResolvedRangeOut?): Boolean =
    delivered && (resolved == null || (resolved.low == null && resolved.high == null && resolved.target == null &&
        resolved.value2_low == null && resolved.value2_high == null))

/** Does the stored row carry an actual range (bounds or target)? A bare favourite is not one. */
fun hasStoredRange(override: MetricRangeOut?): Boolean =
    override != null && (override.low != null || override.high != null || override.target != null ||
        override.value2_low != null || override.value2_high != null)

/**
 * "Use suggested range": the PUT body that fills every component the person has NOT set from the
 * suggestion — in the suggestion's (canonical) unit, values exactly as received — and keeps every
 * component they HAVE set, `target` included (their stored values are converted into that unit).
 * Blood pressure carries both pairs. Null when a stored value cannot be converted.
 * Twin: web EditRangeDialog `useSuggested`, iOS `suggestedRangeUpsert`.
 */
internal fun suggestedRangeUpsert(
    memberId: String,
    metric: String,
    customMetric: String?,
    override: MetricRangeOut?,
    suggested: ResolvedRangeOut,
): MetricRangeUpsert? {
    val sug = drawableBand(suggested)
    val unit = suggested.unit ?: override?.unit
    var failed = false
    fun mine(v: Double?): Double? = v?.let {
        if (override?.unit == unit || metric == "other") it
        else metricValueOrNull(metric, it, override?.unit, unit) ?: run { failed = true; null }
    }
    val request = MetricRangeUpsert(
        member_id = memberId,
        metric_type = metric,
        custom_metric = if (metric == "other") customMetric else null,
        unit = unit,
        low = mine(override?.low) ?: sug.low,
        high = mine(override?.high) ?: sug.high,
        target = mine(override?.target) ?: sug.target,
        value2_low = mine(override?.value2_low) ?: sug.value2Low,
        value2_high = mine(override?.value2_high) ?: sug.value2High,
    )
    return if (failed) null else request
}

/**
 * The weight range a saved weight goal writes: the goal's target beside the person's own low and
 * high, which stay in the unit they were set in. Null when the target has no value in that unit:
 * then nothing is written, because the save replaces the whole range.
 * TWIN: web `lib/ranges.ts` ↔ iOS `UI/Metrics.swift`.
 */
internal fun weightTargetRange(memberId: String, mine: MetricRangeOut?, target: Double, unit: String): MetricRangeUpsert? {
    if (mine?.low == null && mine?.high == null) {
        return MetricRangeUpsert(member_id = memberId, metric_type = "weight", unit = unit, target = target)
    }
    val converted = mine.unit?.let { metricValueOrNull("weight", target, unit, it) } ?: return null
    return MetricRangeUpsert(member_id = memberId, metric_type = "weight", unit = mine.unit,
        low = mine.low, high = mine.high, target = converted)
}

/** "Remove my range": a favourite keeps its star (PUT every bound null — the server leaves
 *  `favorite` alone), anything else deletes the row. Twin: web/iOS `removeRangeIsDelete`. */
internal fun removeRangeDeletesRow(override: MetricRangeOut?): Boolean = override?.favorite != true

/** The body that clears every bound of a favourite's row while keeping the row (and its star). */
internal fun clearedRangeUpsert(memberId: String, metric: String, customMetric: String?, override: MetricRangeOut?): MetricRangeUpsert =
    MetricRangeUpsert(
        member_id = memberId,
        metric_type = metric,
        custom_metric = if (metric == "other") customMetric else null,
        unit = override?.unit,
    )

/**
 * The shared "Choose a range" entry point: shown wherever a metric has no reference range yet
 * (or only part of one) and a suggestion exists. A write action — callers pass it only to a
 * writer (`canEdit`). One composable for every screen; [metricLabel] makes the accessible name
 * specific ("Choose a range for Heart rate").
 */
@Composable
fun ChooseRangeButton(metricLabel: String, onClick: () -> Unit, modifier: Modifier = Modifier, enabled: Boolean = true) {
    Row(modifier) {
        TextButton(
            onClick = onClick,
            enabled = enabled,
            modifier = Modifier.semantics { contentDescription = "${RangeCopy.CHOOSE_RANGE} for $metricLabel" },
        ) { Text(RangeCopy.CHOOSE_RANGE) }
    }
}
