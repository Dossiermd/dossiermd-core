package com.dossiermd.ui

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.dossiermd.ui.design.PendingWrite
import com.dossiermd.ui.design.UNDO_WINDOW_MS
import com.dossiermd.ui.design.UndoHost
import com.dossiermd.ui.design.UndoQueue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * A pending dose-log write must settle when the app is backgrounded, not only when the
 * screen disposes or the five-second timer elapses.
 *
 * Before this fix, `UndoHost` only flushed on its `LaunchedEffect` timer and on `onDispose`.
 * Neither fires when the activity merely STOPS (Home button, task-swipe, another app opening) —
 * the composition stays exactly where it was, so a dose the user swiped and was told was
 * "taken" lived nowhere but memory. Android is free to kill a stopped process outright, which
 * made that dose vanish with no queue entry and nothing to recover. The regression here drives a
 * fake `LifecycleOwner` to `ON_STOP` with the compose clock frozen well short of the five-second
 * window, so the only thing that can have written the dose is the new ON_STOP flush.
 *
 * The write is armed BEFORE the first composition (rather than via a later recomposition), so the
 * observer is guaranteed to be registered by the initial `renderScreen` sync — the test is then
 * purely about whether the ON_STOP transition flushes it, not about recomposition timing.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class UndoHostLifecycleTest {
    @get:Rule val compose = createComposeRule()

    private class FakeOwner : LifecycleOwner {
        val registry = LifecycleRegistry(this)
        override val lifecycle: Lifecycle get() = registry
    }

    @Test
    fun backgroundingTheAppFlushesThePendingWriteWithTheScreenStillMounted() {
        var runs = 0
        val owner = FakeOwner()
        // `Dispatchers.Main.immediate` — the same family as the production `vm.viewModelScope` —
        // rather than `Dispatchers.Unconfined`.
        val commitScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        val queue = UndoQueue()
        queue.arm(PendingWrite("Vitamin D marked taken") { runs++ })

        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        // Freeze the timer well short of UNDO_WINDOW_MS: if anything writes the dose from here,
        // it can only be the ON_STOP path, not the five-second window closing on its own.
        compose.mainClock.autoAdvance = false
        compose.renderScreen {
            CompositionLocalProvider(LocalLifecycleOwner provides owner) {
                UndoHost(queue, commitScope)
            }
        }
        compose.runOnIdle { assertEquals("mounting an armed write must not write it", 0, runs) }

        // Home button / task-swipe: the composition is never torn down, only stopped.
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.CREATED }
        compose.waitUntil(5_000) { runs == 1 }
        compose.runOnIdle {
            assertEquals("ON_STOP must flush the pending write before the process can die", 1, runs)
            assertNull("the queue is settled afterwards", queue.pending)
        }
    }

    @Test
    fun aLaterDisposeAfterOnStopDoesNotWriteTheDoseTwice() {
        var runs = 0
        val owner = FakeOwner()
        val commitScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        val queue = UndoQueue()
        queue.arm(PendingWrite("Vitamin D marked taken") { runs++ })
        var mounted by mutableStateOf(true)

        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        compose.mainClock.autoAdvance = false
        compose.renderScreen {
            CompositionLocalProvider(LocalLifecycleOwner provides owner) {
                if (mounted) UndoHost(queue, commitScope)
            }
        }

        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.CREATED }
        compose.waitUntil(5_000) { runs == 1 }

        // The process survived the stop after all, and the user later navigates away for real.
        compose.runOnIdle { mounted = false }
        compose.waitForIdle()
        assertEquals("a real dispose after ON_STOP must not re-write a settled dose", 1, runs)
    }

    /** Two screens show one queue — Today's row opens the regimen inside a dose's window. The first
     *  host to leave settles nothing: the window runs on in the other, whose Undo still works. The
     *  last host leaving writes the dose, once. */
    @Test
    fun aHostLeavingWhileAnotherStillShowsTheQueueLeavesTheWindowOpen() {
        var runs = 0
        val commitScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        val queue = UndoQueue()
        queue.arm(PendingWrite("Vitamin D marked taken") { runs++ })
        var today by mutableStateOf(true)
        var regimen by mutableStateOf(true)

        compose.mainClock.autoAdvance = false
        compose.renderScreen {
            androidx.compose.foundation.layout.Column {
                if (today) UndoHost(queue, commitScope)
                if (regimen) UndoHost(queue, commitScope)
            }
        }
        compose.runOnIdle { today = false }
        repeat(3) { compose.mainClock.advanceTimeByFrame() }
        compose.runOnIdle {
            assertEquals("the other host still shows the window", 0, runs)
            assertEquals("Vitamin D marked taken", queue.pending?.message)
        }

        compose.runOnIdle { regimen = false }
        compose.mainClock.advanceTimeByFrame()
        compose.waitUntil(5_000) { runs == 1 }
        compose.runOnIdle {
            assertEquals("the last host leaving writes it once", 1, runs)
            assertNull(queue.pending)
        }
    }

    /** A second swipe and leaving the screen in the same frame: the host last composed with the
     *  FIRST write, so a leave keyed only to it would settle nothing and forget the second. */
    @Test
    fun leavingInTheSameFrameAsASecondSwipeStillWritesTheSecond() {
        var firstRuns = 0
        var secondRuns = 0
        val commitScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        val queue = UndoQueue()
        queue.arm(PendingWrite("Vitamin D marked taken") { firstRuns++ })
        var mounted by mutableStateOf(true)

        compose.renderScreen { if (mounted) UndoHost(queue, commitScope) }
        compose.waitForIdle()
        val before = compose.mainClock.currentTime

        compose.runOnIdle {
            // Both in one frame: the displaced first write is the caller's to commit (as DoseLogState does).
            queue.arm(PendingWrite("Magnesium marked taken") { secondRuns++ })?.let { commitScope.launch { it() } }
            mounted = false
        }
        compose.waitForIdle()
        // Idle came from the host leaving, not from the second write's own five-second window running out.
        assertTrue(
            "settled by the leave, not the timer (${compose.mainClock.currentTime - before} ms)",
            compose.mainClock.currentTime - before < UNDO_WINDOW_MS,
        )
        assertEquals("the displaced first write is written once", 1, firstRuns)
        assertEquals("the second write is written once, not forgotten", 1, secondRuns)
        assertNull(queue.pending)
    }
}
