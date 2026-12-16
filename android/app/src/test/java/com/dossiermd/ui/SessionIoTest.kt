package com.dossiermd.ui

import android.os.Looper
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.withContext
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import androidx.lifecycle.viewModelScope
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.LooperMode

/** Session IO must also leave Main available in Robolectric tests without a Compose rule. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@LooperMode(LooperMode.Mode.PAUSED)
class SessionIoTest {
    @get:org.junit.Rule val cleanup = SessionHarnessCleanupRule()

    @Test fun fixtureCleanupJoinsViewModelsAndIndependentSenders() {
        val api = FakeApi()
        try {
            val repo = api.repository()
            val model = testViewModel(repo)
            val modelJob = requireNotNull(model.viewModelScope.coroutineContext[Job])
            val sender = org.robolectric.util.ReflectionHelpers.getField<CoroutineScope>(repo, "vaultScope")
            val refresh = org.robolectric.util.ReflectionHelpers.getField<CoroutineScope>(repo.tokens, "refreshScope")
            val started = CompletableDeferred<Unit>()
            val finished = CompletableDeferred<Unit>()
            val work = sender.launch {
                started.complete(Unit)
                try { awaitCancellation() } finally { finished.complete(Unit) }
            }
            runSessionIo { started.await() }
            cleanup.close()
            assertTrue(modelJob.isCompleted)
            assertTrue(modelJob.isCancelled)
            assertTrue(work.isCompleted)
            assertTrue(finished.isCompleted)
            assertTrue(requireNotNull(sender.coroutineContext[Job]).isCompleted)
            assertTrue(requireNotNull(refresh.coroutineContext[Job]).isCompleted)
        } finally { cleanup.close(); api.stop() }
    }

    @Test fun sessionIoRunsOffMainAndPumpsMainPublication() {
        assertSame(Looper.getMainLooper(), Looper.myLooper())
        val published = runSessionIo {
            assertFalse(Looper.myLooper() == Looper.getMainLooper())
            withContext(Dispatchers.Main.immediate) {
                Looper.myLooper() == Looper.getMainLooper()
            }
        }
        assertTrue(published)
    }

    @Test fun sessionIoPropagatesTheOriginalFailure() {
        val failure = IllegalStateException("synthetic session failure")
        val result = runCatching { runSessionIo<Unit> { throw failure } }
        val propagated = result.exceptionOrNull()
        assertEquals(failure.javaClass, propagated?.javaClass)
        assertEquals(failure.message, propagated?.message)
        // Coroutine stack-trace recovery may copy it at a dispatcher boundary. The original
        // must still be available directly or as that same-type, same-message copy's cause.
        assertSame(failure, if (propagated === failure) propagated else propagated?.cause)
    }

    @Test fun stalledSessionIoFailsFastAndCancelsItsWorker() {
        val cancelled = CompletableDeferred<Unit>()
        val result = runCatching {
            runSessionIo(timeoutMs = 1_000) {
                try { awaitCancellation() } finally { cancelled.complete(Unit) }
            }
        }
        assertTrue(result.exceptionOrNull() is AssertionError)
        runSessionIo { cancelled.await() }
        assertTrue(cancelled.isCompleted)
    }
}
