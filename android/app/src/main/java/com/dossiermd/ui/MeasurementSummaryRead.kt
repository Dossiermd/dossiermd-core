package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MeasurementOut

/*
 * The Compose read adapters over the repository's exact-scope summary wrapper. One
 * complete label/analytics summary per scope, validated by `summaryForScope`; while a read is
 * pending, failed or mismatched the state is unavailable — never a local band or a placeholder
 * from another scope. TWIN: web `lib/useMeasurementSummary.ts` (useMeasurementSummary /
 * useReadingPolicies) ↔ iOS `UI/MeasurementSummaryRead.swift`.
 */

/** The validated summary state for one exact scope; unavailable without a repo, family or scope. */
@Composable
internal fun rememberSummaryState(repo: DossierMDRepository?, familyId: String?, scope: SummaryScope?, refresh: Any? = null): SummaryState {
    if (repo == null || familyId == null || scope == null) return SummaryState.Unavailable()
    // `load` keeps its last answer while a new key loads: another scope starts over, as loading.
    return key(scope) {
        val read by load(listOf(repo, familyId, scope, "summary-scope", refresh)) { repo.measurementSummaryState(familyId, scope) }
        stateForScope(read, scope)
    }
}

/** The one way back from a summary that could not be read. TWIN: iOS `SummaryRetryButton`. */
@Composable
internal fun SummaryRetryButton(onRetry: () -> Unit) {
    TextButton(onClick = onRetry) { Text("Try again") }
}

/**
 * A read's state checked again against the CURRENT scope. `load` keeps its last value while a new
 * key loads, so without this a Ready for the previous person/series/window would show the old band
 * until the new read lands. TWIN: web and iOS key the read by scope.
 */
internal fun stateForScope(read: Result<SummaryState>?, scope: SummaryScope): SummaryState =
    when (val state = read?.getOrNull()) {
        is SummaryState.Ready -> summaryForScope(state.summary, scope)
        // A window too large to summarise says so, in the read-budget copy.
        null -> readBudgetMessage(read?.exceptionOrNull())?.let { SummaryState.Unavailable(it) }
            ?: SummaryState.Unavailable(pending = read == null)
        else -> state
    }

/**
 * Per-reading label policy: one label-only summary per visible series span. Each row is then
 * judged on its own canonical values (`readingStatus`), never on another row's or the window's
 * latest verdict.
 */
@Composable
internal fun rememberReadingPolicies(
    repo: DossierMDRepository?,
    familyId: String?,
    rows: List<MeasurementOut>,
    // Reads the policies again when it changes, for a caller that shows a day's total from them.
    refresh: Any? = null,
): (MeasurementOut) -> SummaryState {
    val zone = displayZone()
    val groups = rows.groupBy(::summarySeriesKey)
    val states = HashMap<String, SummaryState>()
    for ((series, group) in groups) {
        key(series) {
            val scope = visibleSpanScope(group, zone)
            states[series] = rememberSummaryState(repo, familyId, scope, refresh)
        }
    }
    return { row -> states[summarySeriesKey(row)] ?: SummaryState.Unavailable() }
}
