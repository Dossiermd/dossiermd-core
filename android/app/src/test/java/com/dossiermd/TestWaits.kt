package com.dossiermd

import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.EmptyCoroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout

internal fun <T> runBlockingWithTimeout(
    context: CoroutineContext = EmptyCoroutineContext,
    block: suspend CoroutineScope.() -> T,
): T = runBlocking(context) { withTimeout(10_000, block) }

// These fixtures use real IO workers. Their deadlines must not run on runTest's virtual clock,
// which can skip to the timeout before a worker on another dispatcher has even started.
internal suspend fun <T> Deferred<T>.awaitWithTimeout(): T = withContext(Dispatchers.IO) {
    withTimeout(10_000) { await() }
}

internal suspend fun Job.joinWithTimeout() = withContext(Dispatchers.IO) {
    withTimeout(10_000) { join() }
}

internal suspend fun Deferred<*>.awaitRetiredWithTimeout() {
    try {
        awaitWithTimeout()
    } catch (cancelled: CancellationException) {
        // Propagate an exposed deadline. Fixtures also record their gate timeouts independently:
        // an already-cancelled Deferred can retain its earlier cancellation cause instead.
        if (cancelled is TimeoutCancellationException) throw cancelled
    }
}
