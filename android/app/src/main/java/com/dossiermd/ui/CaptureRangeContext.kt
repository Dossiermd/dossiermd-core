package com.dossiermd.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.*
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ResolvedRangeOut
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor

/*
 * The ONE capture comparison for manual entry, voice review and document review. The
 * draft's own entered values are compared (`captureStatus`) with the SERVER-RESOLVED policy of the
 * draft's person, series and proposed account date (a label-only summary, hist 12 / AGP 0). No
 * local default, override or condition matching: without a delivered policy the comparison says it
 * is unavailable. It never gates Save/Confirm/Import.
 *
 * TWIN: web `components/CaptureRangeContext.tsx` ↔ iOS `UI/CaptureRangeContext.swift`.
 */
const val CAPTURE_UNAVAILABLE = "Target comparison unavailable"
val CAPTURE_LABELS = mapOf("high" to RangeCopy.ABOVE, "low" to RangeCopy.BELOW, "normal" to RangeCopy.WITHIN)

data class CaptureComparison(val status: String?, val band: String?)

/** Pure: the comparison a capture surface shows for this draft and policy. TWIN: web `captureComparison`. */
fun captureComparison(draft: CaptureDraft, policy: SummaryState): CaptureComparison {
    val status = captureStatus(draft, policy)
    val range = (policy as? SummaryState.Ready)?.summary?.resolved_range
    val shown = drawableBand(effectiveRange(range, draft.metric, draft.unit))
    // Without a draft unit the band stays in the delivered range's own unit, so name that one.
    val unit = (draft.unit?.ifBlank { null } ?: range?.unit?.ifBlank { null })?.let { " $it" }.orEmpty()
    val band = if (status != null && range != null && shown.low != null && shown.high != null) {
        "${range.label} ${fmtBand(shown.low, shown.high, shown.value2Low, shown.value2High)}$unit"
    } else null
    return CaptureComparison(status, band)
}

/** The label-only policy for a draft's person/series/proposed account date; unavailable while it loads.
 *  A new [reload] re-reads the same scope (after the range editor saved), keeping the shown answer
 *  until the new one lands. */
@Composable
internal fun rememberCapturePolicy(repo: DossierMDRepository, familyId: String, draft: CaptureDraft?, reload: Int = 0): SummaryState {
    val zone = displayZone()
    val customUnit = draft?.let { if (it.metric == "other") it.unit else null }
    val day = draft?.let { accountDayWindow(it.measuredAt, zone)?.start }
    val scope = remember(draft?.memberId, draft?.metric, draft?.customMetric, customUnit, day, zone.id) {
        draft?.let { captureScope(it, zone) }
    }
    if (scope == null) return SummaryState.Unavailable()
    val read by load(listOf(repo, familyId, scope, "capture-policy", reload)) { repo.measurementSummaryState(familyId, scope) }
    return stateForScope(read, scope)
}

/**
 * The person a single-entry log dialog's "Choose a range" offer saves a range for.
 * Only the single-entry CREATE dialog passes one; editing, the day sheet and the compact
 * review rows (voice, document) never do. [enabled] is false while the reading's save is pending
 * (the form is locked). TWIN: web `offerRangeFor` ↔ iOS `CaptureRangeOffer`.
 */
data class CaptureRangeOffer(val memberId: String, val memberName: String, val enabled: Boolean = true)

/** Context only: an unavailable policy never prevents saving a measured value. */
@Composable
internal fun CaptureRangeContext(repo: DossierMDRepository, familyId: String, draft: CaptureDraft?, offerRange: CaptureRangeOffer? = null) {
    var reload by remember { mutableIntStateOf(0) }
    val policy = rememberCapturePolicy(repo, familyId, draft, reload)
    if (draft == null) return
    val comparison = captureComparison(draft, policy)
    val status = comparison.status
    val range = if (status == null) null
        else effectiveRange((policy as? SummaryState.Ready)?.summary?.resolved_range, draft.metric, draft.unit)
    // No size modifiers on the wrappers: the line lays out exactly as it did unwrapped.
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        // The log dialog's line — the offer row, or the verdict label and band — is ONE polite live
        // region (the Box keeps one semantics node across the switch): saving a range from the offer
        // unmounts the focused "Choose a range" button, and TalkBack must still hear the verdict that
        // replaces it. The reference strips name the typed value, so they stay outside it (typing is
        // never announced). Review rows have no offer to replace and stay quiet.
        // TWIN: web `aria-live` ↔ iOS announcement after a saved range.
        Box(if (offerRange != null) Modifier.semantics { liveRegion = LiveRegionMode.Polite } else Modifier) {
            if (status == null) {
                CaptureRangeUnavailable(repo, familyId, draft, policy, offerRange) { reload++ }
            } else {
                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(CAPTURE_LABELS.getValue(status), style = MaterialTheme.typography.labelMedium)
                    comparison.band?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                }
            }
        }
        if (range != null) {
            val band = drawableBand(range)
            val bp = draft.metric == "blood_pressure"
            // A pair's strips say which half is out; a single value's verdict is already above.
            CaptureReferenceStrip(if (bp) "Systolic" else "Reading", draft.value, band.low, band.high, draft.unit,
                classifyComponent(draft.value, range, "value"), showText = bp)
            if (bp) CaptureReferenceStrip("Diastolic", draft.value2, band.value2Low, band.value2High, draft.unit,
                draft.value2?.let { classifyComponent(it, range, "value2") })
        }
    }
}

/**
 * The line shown when there is no comparison: "Target comparison unavailable", or — in the
 * single-entry log dialog ([offerRange]), for a series that is not a per-day total, when the policy
 * was delivered by a reachable DossierMD and holds no bound of the person's own — "No range set
 * yet" with the canonical "Choose a range" entry point. It opens the canonical range editor
 * pre-filled from the delivered suggestion; saving re-reads the policy ([onRangeSaved]), Cancel
 * changes nothing. A policy the vault answered while offline is not offered: range writes are not
 * queued. Never gates Save.
 * TWIN: web `CaptureRangeContext` offer ↔ iOS `CaptureRangeContext` offer.
 */
@Composable
internal fun CaptureRangeUnavailable(
    repo: DossierMDRepository,
    familyId: String,
    draft: CaptureDraft,
    policy: SummaryState,
    offerRange: CaptureRangeOffer?,
    onRangeSaved: () -> Unit,
) {
    val ready = policy as? SummaryState.Ready
    // One logged amount of a per-day total is never compared (`captureStatus`), so a range chosen
    // here could never change the line: a cumulative series is not offered one.
    val perDay = isCumulativeMetric(draft.metric, draft.customMetric) || ready?.summary?.daily_totals != null
    if (offerRange == null || perDay ||
        !offersRangeChoice(ready != null && !OfflineState.offline, ready?.summary?.resolved_range)) {
        MutedText(CAPTURE_UNAVAILABLE)
        return
    }
    var editing by remember { mutableStateOf(false) }
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Box(Modifier.weight(1f)) { MutedText(RangeCopy.NO_RANGE_YET) }
        ChooseRangeButton(prettyMetric(draft.metric, draft.customMetric), onClick = { editing = true }, enabled = offerRange.enabled)
    }
    if (editing) {
        EditRangeDialog(
            repo, familyId, offerRange.memberId, offerRange.memberName, draft.metric, draft.customMetric, draft.unit,
            override = null,
            onDismiss = { editing = false },
            onSaved = { editing = false; onRangeSaved() },
            suggested = ready?.summary?.suggested_range,
            summaryDelivered = true,
        )
    }
}

/** One component's strip: the scale is visual padding around the delivered band; the marker and
 *  label always describe the edited value, including values beyond the drawn ends. */
@Composable
private fun CaptureReferenceStrip(label: String, value: Double?, low: Double?, high: Double?, unit: String?, verdict: String?, showText: Boolean = true) {
    if (value == null || verdict == null || low == null || high == null || !low.isFinite() || !high.isFinite() || low >= high) return
    val valueDescription = "$label: ${trim(value)} ${unit.orEmpty()} · ${CAPTURE_LABELS.getValue(verdict)}"
    if (showText) Text(valueDescription, style = MaterialTheme.typography.labelMedium)
    val bandColor = toneColor(Tone.SAGE)
    val trackColor = MaterialTheme.colorScheme.surfaceContainerHighest
    val markerColor = MaterialTheme.colorScheme.onSurface
    val outlineColor = MaterialTheme.colorScheme.surface
    Canvas(Modifier.fillMaxWidth().height(24.dp).semantics { contentDescription = "$valueDescription; target ${fmtReadingValue(low)} to ${fmtReadingValue(high)}" }) {
        val span = high - low
        val start = low - span / 2
        val fraction = ((value - start) / (span * 2)).coerceIn(0.0, 1.0).toFloat()
        val radius = 5.dp.toPx()
        val y = size.height / 2
        drawRoundRect(trackColor, Offset(0f, y - 3.dp.toPx()), Size(size.width, 6.dp.toPx()), androidx.compose.ui.geometry.CornerRadius(3.dp.toPx()))
        drawRect(bandColor, Offset(size.width * .25f, y - 3.dp.toPx()), Size(size.width * .5f, 6.dp.toPx()))
        val x = (size.width * fraction).coerceIn(radius, size.width - radius)
        drawCircle(outlineColor, radius + 2.dp.toPx(), Offset(x, y))
        drawCircle(markerColor, radius, Offset(x, y))
    }
}

/** A delivered policy's band for display beside a manual BP pair; null without one. */
internal fun captureBand(policy: SummaryState, metric: String, unit: String?): Pair<ResolvedRangeOut, DrawableBand>? {
    val range = effectiveRange((policy as? SummaryState.Ready)?.summary?.resolved_range, metric, unit) ?: return null
    return range to drawableBand(range)
}
