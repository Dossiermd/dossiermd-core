package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.dossiermd.data.offline.OfflinePolicy

/** Session/person-scoped memory owned by MainShell. It keeps the hub's extent stable while a
 * returned destination refetches. This is not a vault dataset or persistent medical-data cache. */
internal class TrendsReadSnapshot {
    var metrics: Result<List<TrendMetricRow>>? by mutableStateOf(null)
    val trackers = mutableStateMapOf<TrendTracker, Result<TrackerSummary>>()

    fun metrics(current: Result<List<TrendMetricRow>>?): Result<List<TrendMetricRow>>? = retainedTrendRead(metrics, current)
    fun tracker(tracker: TrendTracker, current: Result<TrackerSummary>?): Result<TrackerSummary>? = retainedTrendRead(trackers[tracker], current)
}

/** Pending/unreachable refreshes retain readable content; an authoritative error replaces it. */
private fun <T> retainedTrendRead(previous: Result<T>?, current: Result<T>?): Result<T>? = when {
    current == null -> previous
    current.isFailure && previous?.isSuccess == true && OfflinePolicy.isUnreachable(current.exceptionOrNull()!!) -> previous
    else -> current
}
