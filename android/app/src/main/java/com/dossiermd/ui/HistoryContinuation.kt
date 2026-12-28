package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.CollectedHistory
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

// The ONE "there is older history" control. TWIN: web `components/HistoryContinuation.tsx`
// ↔ iOS `UI/HistoryContinuation.swift`; the collectors are `data/HistoryPage.kt`.
const val HISTORY_LOAD_MORE = "Load more"
const val HISTORY_LOADING = "Loading…"
const val HISTORY_LOAD_FAILED = "Could not load more history. Try again."
/** Said instead of a total computed from a list that is not the whole history. */
const val HISTORY_TOTALS_INCOMPLETE = "Load the rest of this history to calculate totals."

/**
 * A screen's collected window plus whatever "Load more" appended to it. Keyed on the window the
 * screen's read delivered, so a refresh starts over from that fresh first window.
 */
@Stable
class HistoryContinuationState<T>(
    initial: CollectedHistory<T>?,
    private val idOf: (T) -> String,
    private val fetch: suspend (cursor: String) -> CollectedHistory<T>,
) {
    var window by mutableStateOf(initial); private set
    var busy by mutableStateOf(false); private set
    var failed by mutableStateOf(false); private set

    /** Everything collected so far (null until the screen's own read landed). */
    val items: List<T>? get() = window?.items
    /** True only when the server said there is nothing older. */
    val complete: Boolean get() = window?.complete ?: true

    /** Fetch the next window from the unconsumed cursor and append it, deduplicated by id. */
    suspend fun loadMore() {
        val current = window ?: return
        val cursor = current.nextCursor ?: return
        if (busy) return
        busy = true
        failed = false
        try {
            val next = fetch(cursor)
            // A refresh that replaced the window while this was on the wire wins.
            if (window === current) window = current.merging(next, idOf)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            failed = true
        } finally {
            busy = false
        }
    }
}

/** The continuation for [window] (the screen read's answer); [fetch] resumes it from a cursor. */
@Composable
fun <T> rememberHistoryContinuation(
    window: CollectedHistory<T>?,
    idOf: (T) -> String,
    fetch: suspend (cursor: String) -> CollectedHistory<T>,
): HistoryContinuationState<T> {
    val latestFetch by rememberUpdatedState(fetch)
    // Pages loaded before a private key arrived are short, even when the first one comes back equal.
    return remember(window, PrivateOmitted.rereadFor) { HistoryContinuationState(window, idOf) { latestFetch(it) } }
}

/** Renders nothing for a complete history; otherwise "Load more" (and the failure line). */
@Composable
fun HistoryContinuation(state: HistoryContinuationState<*>, modifier: Modifier = Modifier) {
    if (state.window == null || state.complete) return
    val scope = rememberCoroutineScope()
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        if (state.failed || state.window?.nextCursor == null) {
            Text(
                HISTORY_LOAD_FAILED,
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
        if (state.window?.nextCursor != null) {
            OutlinedButton(onClick = { scope.launch { state.loadMore() } }, enabled = !state.busy) {
                Text(if (state.busy) HISTORY_LOADING else HISTORY_LOAD_MORE)
            }
        }
    }
}

