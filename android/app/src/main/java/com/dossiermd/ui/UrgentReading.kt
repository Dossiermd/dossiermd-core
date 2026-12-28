package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.dossiermd.data.MeasurementUrgencyOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.theme.Tone
import kotlin.math.floor
import kotlin.math.roundToLong
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope

/*
 * The prompt for a very high blood pressure or very low glucose reading. The server decides that a
 * person's LATEST reading is urgent (`measurement_urgency` in app/services/measurement_policy.py);
 * this only decides how long it prompts and what it says. Fixed wording, never a diagnosis.
 *
 * TWIN: web/src/lib/urgentReading.ts ↔ iOS UI/UrgentReading.swift, on
 * tests/fixtures/urgent_reading_v1.json.
 */

/** An urgent reading older than this is history, not a prompt. */
internal const val URGENT_MAX_AGE_HOURS = 48

internal const val URGENT_CHECK_FAILED = "Couldn't check for very high or very low readings."

internal fun urgentReadingIsFresh(observedAt: String, nowMs: Long): Boolean =
    // An unreadable date reads as 1970, so it is never fresh.
    nowMs - measuredMillis(observedAt) <= URGENT_MAX_AGE_HOURS * 3_600_000L

/** Null for a trigger this version doesn't know. */
internal fun urgentReadingCopy(trigger: String, glucoseUnit: String): String? = when (trigger) {
    "bp_very_high" -> "Very high reading (180/120 or above). If you feel unwell, get medical help."
    "glucose_very_low" -> {
        // Below 3.0 mmol/L is below 54.05 mg/dL: 54 or below in whole mg/dL.
        val limit = if (glucoseUnit == "mg/dL") "54 mg/dL or below" else "below 3.0 mmol/L"
        "Very low reading ($limit). If you feel unwell, get medical help."
    }
    else -> null
}

/** The chart the prompt opens. */
internal fun urgentReadingMetric(trigger: String): String =
    if (trigger == "glucose_very_low") "blood_glucose" else "blood_pressure"

/** The reading behind the prompt. [at] is its formatted date and time. */
internal fun urgentEvidence(u: MeasurementUrgencyOut, glucoseUnit: String, at: String): String {
    val value = u.value ?: 0.0
    val reading = when {
        u.trigger != "glucose_very_low" ->
            "${value.roundToLong()}${u.value2?.let { "/${it.roundToLong()}" }.orEmpty()} mmHg"
        glucoseUnit == "mg/dL" ->
            "${(metricValueOrNull("blood_glucose", value, "mmol/L", "mg/dL") ?: 0.0).roundToLong()} mg/dL"
        // Cut, not rounded: 2.997 must not read "3".
        else -> "${(floor(value * 100 + 1e-6) / 100).toString().removeSuffix(".0")} mmol/L"
    }
    return "latest $reading · $at"
}

internal data class UrgentPrompt(val id: String, val memberId: String, val urgency: MeasurementUrgencyOut)

/** Every prompt to show, newest reading first. [eligible] are the living people on the roster. */
internal fun urgentPrompts(summaries: List<SeriesSummaryOut>, eligible: Set<String>, nowMs: Long): List<UrgentPrompt> =
    summaries.mapNotNull { s ->
        val member = s.member_id?.takeIf { s.complete && it in eligible } ?: return@mapNotNull null
        s.urgency?.takeIf { urgentReadingCopy(it.trigger, "mmol/L") != null && urgentReadingIsFresh(it.observed_at, nowMs) }
            ?.let { UrgentPrompt("urgent:$member:${it.trigger}", member, it) }
    }.sortedWith(compareByDescending<UrgentPrompt> { measuredMillis(it.urgency.observed_at) }.thenBy { it.id })

/**
 * One family's last good answers, one read per metric, so a heavy series can't fail the other's
 * check. A failed read keeps what the last good one said and sets [failed].
 */
internal class UrgentCheck {
    private var answers by mutableStateOf<Map<String, List<SeriesSummaryOut>>>(emptyMap())
    val summaries: List<SeriesSummaryOut> get() = answers.values.flatten()
    var failed by mutableStateOf(false)
        private set

    suspend fun run(read: suspend (metric: String) -> List<SeriesSummaryOut>) = coroutineScope {
        val results = listOf("blood_pressure", "blood_glucose")
            .map { metric -> async { metric to boundedRead { read(metric) } } }.awaitAll()
        results.forEach { (metric, result) -> result.onSuccess { answers = answers + (metric to it) } }
        failed = results.any { it.second.isFailure }
    }
}

/** Bumped by the `measurements` realtime event, so a reading just saved is checked at once. */
object MeasurementsRefresh {
    var version by mutableIntStateOf(0)
    fun bump() {
        version++
    }
}

/** One card per prompt, first on Today. A failed check says so: silence would read as an all-clear. */
@Composable
internal fun UrgentReadings(
    prompts: List<UrgentPrompt>,
    members: List<MemberDto>,
    glucoseUnit: String,
    failed: Boolean,
    onOpen: (UrgentPrompt) -> Unit,
    onRetry: () -> Unit,
) {
    prompts.forEach { prompt ->
        val name = members.find { it.id == prompt.memberId }?.display_name.orEmpty()
        SectionCard(tone = Tone.CLAY) {
            Column(Modifier.semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite }) {
                Text(name, style = MaterialTheme.typography.titleSmall)
                Text(urgentReadingCopy(prompt.urgency.trigger, glucoseUnit).orEmpty(), style = MaterialTheme.typography.bodyLarge)
                Text(
                    urgentEvidence(prompt.urgency, glucoseUnit, fmtDateTime(prompt.urgency.observed_at)),
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            val metricName = metricLabel(urgentReadingMetric(prompt.urgency.trigger)).lowercase()
            TextButton(
                onClick = { onOpen(prompt) },
                modifier = Modifier.semantics { contentDescription = "See the $metricName chart for $name" },
            ) { Text("See the chart") }
        }
    }
    if (failed) SectionReadError(URGENT_CHECK_FAILED, onRetry)
}
