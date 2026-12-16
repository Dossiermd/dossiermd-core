package com.dossiermd.ui

import androidx.compose.runtime.Composable

/** Display is retained independently of the latest read's permission to choose a write.
 * Twins: web readPresentation/currentRead ↔ iOS RetainedRead.swift. */
internal data class ScopedReadState<T>(
    val data: T? = null,
    val loading: Boolean = true,
    val error: Throwable? = null,
    val succeededAt: Long? = null,
    val attemptedAt: Long? = null,
    val current: Result<T>? = null,
    val failure: ReadFailure? = null,
    val result: Result<T>? = null,
)

@Composable
internal fun <T> scopedRead(
    identity: Any?,
    refresh: Any?,
    // Kept for source compatibility. Display retention is now canonical for every scoped read.
    @Suppress("UNUSED_PARAMETER") retainOnRefreshFailure: Boolean = false,
    now: () -> Long = System::currentTimeMillis,
    read: suspend () -> T,
): ScopedReadState<T> {
    val state = loadRetained(identity, refresh, now, read)
    return ScopedReadState(
        data = state.result?.getOrNull(), loading = state.loading || state.attemptedAt == null,
        error = state.readError, succeededAt = state.succeededAt, attemptedAt = state.attemptedAt,
        current = state.current, failure = state.failure, result = state.result,
    )
}
