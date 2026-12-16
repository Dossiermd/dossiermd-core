package com.dossiermd.ui

import com.dossiermd.ui.design.PendingWrite
import com.dossiermd.ui.design.UNDO_WINDOW_MS
import com.dossiermd.ui.design.UndoQueue
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The swipe-to-take transaction, which is the part of the gesture table that touches a medical
 * record. `android/CLAUDE.md` (UI conventions): "neither writes until it expires — the timer is the
 * transaction, not an optimistic write plus a compensating delete."
 *
 * Everything here drives [UndoQueue] directly rather than through a composition, which is why
 * the queue holds no coroutines and returns its writes instead of running them. The property
 * under test is arithmetic, not timing: **every armed write settles exactly once** — never
 * twice (a double-logged dose) and never zero times when the user did not undo (a dose the app
 * said it recorded and did not).
 */
class UndoTransactionTest {

    private fun counter(): Pair<PendingWrite, () -> Int> {
        var runs = 0
        val write = PendingWrite("marked taken") { runs++ }
        return write to { runs }
    }

    @Test
    fun `arming writes nothing`() {
        val q = UndoQueue()
        val (write, runs) = counter()
        assertNull("arming an empty queue displaces nothing", q.arm(write))
        assertEquals("the swipe itself must not write", 0, runs())
        assertNotNull("the bar needs something to show", q.pending)
    }

    @Test
    fun `undo writes nothing, ever`() = runBlocking {
        val q = UndoQueue()
        val (write, runs) = counter()
        q.arm(write)
        q.undo()

        assertNull(q.pending)
        assertEquals("undo must leave no trace in the record", 0, runs())
        // And the window cannot be reopened by a later flush.
        assertNull("a discarded write is settled for good", q.flush())
        assertEquals(0, runs())
    }

    @Test
    fun `the window closing writes exactly once`() = runBlocking {
        val q = UndoQueue()
        val (write, runs) = counter()
        q.arm(write)

        q.flush()?.invoke()
        assertEquals(1, runs())
        assertNull("the queue is empty afterwards", q.pending)
    }

    @Test
    fun `the timer and the screen leaving cannot both write`() = runBlocking {
        // The real race: the five seconds elapse at the same moment the user navigates away, so
        // LaunchedEffect and onDispose both call flush. A dose logged twice is the bug this
        // exists to make impossible.
        val q = UndoQueue()
        val (write, runs) = counter()
        q.arm(write)

        q.flush()?.invoke() // the timer
        q.flush()?.invoke() // onDispose, immediately after
        assertEquals("settled once, by whichever got there first", 1, runs())
    }

    @Test
    fun `a second swipe commits the first and never drops it`() = runBlocking {
        val q = UndoQueue()
        val (first, firstRuns) = counter()
        val (second, secondRuns) = counter()

        q.arm(first)
        // Arming displaces the first, which must be written rather than forgotten: the user's
        // window for THAT one ended when they acted again.
        q.arm(second)?.invoke()
        assertEquals("the displaced write is not lost", 1, firstRuns())
        assertEquals("the new one is still pending", 0, secondRuns())

        q.flush()?.invoke()
        assertEquals(1, secondRuns())
        assertEquals("and the first did not run twice", 1, firstRuns())
    }

    @Test
    fun `undoing the second leaves the first written`() = runBlocking {
        val q = UndoQueue()
        val (first, firstRuns) = counter()
        val (second, secondRuns) = counter()

        q.arm(first)
        q.arm(second)?.invoke()
        q.undo()

        assertEquals("the first was already committed by the second swipe", 1, firstRuns())
        assertEquals("only the undone one is absent", 0, secondRuns())
    }

    @Test
    fun `the displaced write's own window closing leaves the new one armed`() = runBlocking {
        // The host's timer and dispose are keyed on one write and run after a second swipe has
        // replaced it; settling "whatever is pending" there committed the new write at once.
        val q = UndoQueue()
        val (first, firstRuns) = counter()
        val (second, secondRuns) = counter()

        q.arm(first)
        q.arm(second)?.invoke()
        assertNull("the displaced write was already claimed by arm", q.flush(first))
        assertEquals("the new write keeps its window", second, q.pending)
        assertEquals(0, secondRuns())

        q.flush(second)?.invoke()
        assertNull(q.pending)
        assertEquals("each written exactly once", 1 to 1, firstRuns() to secondRuns())
        assertNull("and never again", q.flush(second))
    }

    @Test
    fun `only the last host to stop showing the queue is told to settle it`() {
        // Today and Regimen show one queue; opening one from the other overlaps their hosts.
        val q = UndoQueue()
        val today = Any()
        val regimen = Any()
        q.attachHost(today)
        q.attachHost(regimen)
        assertEquals("another host still shows the bar", false, q.detachHost(today))
        assertEquals("the last one leaving settles", true, q.detachHost(regimen))
        assertEquals("a host that already left changes nothing", true, q.detachHost(today))
    }

    @Test
    fun `claim hands the write over once`() {
        val (write, runs) = counter()
        assertNotNull(write.claim())
        assertNull("a settled write never yields its body again", write.claim())
        assertTrue(write.isSettled)
        assertEquals("claim does not run it — the caller does", 0, runs())
    }

    @Test
    fun `the window is the five seconds the design specifies`() {
        assertEquals(5_000L, UNDO_WINDOW_MS)
    }
}
