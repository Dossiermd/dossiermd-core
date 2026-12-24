package com.dossiermd.ui.design

import androidx.activity.compose.LocalActivity
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.navigation.NavBackStackEntry
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * The undo window. `android/CLAUDE.md` (UI conventions): five seconds, and **the timer is the transaction**.
 *
 * Nothing is sent when the user swipes (a dose is only put on the phone's own disk, held back, so a
 * crash cannot lose it). The write happens when this window closes, so an
 * undo leaves no trace in the record at all — not an entry plus a compensating delete. That
 * distinction is the whole point on a medication: a dose that was logged and then deleted is
 * still an audit-log event and still a row someone can find, and neither is true of a dose the
 * user changed their mind about within five seconds.
 */
const val UNDO_WINDOW_MS = 5_000L

/**
 * One armed-but-unwritten action.
 *
 * [claim] hands back the write exactly once and never again, which is the property that
 * matters: a medication dose written twice is a worse bug than one written not at all, and the
 * timer, a second swipe and leaving the screen can all race to settle the same pending write.
 */
class PendingWrite(
    /** What the undo bar says happened, e.g. "Vitamin D marked taken". */
    val message: String,
    private val onDiscard: () -> Unit = {},
    private val write: suspend () -> Unit,
) {
    private var settled = false

    /** The write, on the first call only. Null afterwards — it has already been settled. */
    fun claim(): (suspend () -> Unit)? {
        if (settled) return null
        settled = true
        return write
    }

    /** Settle without writing. The user pressed Undo, so the record never learns of it. */
    fun discard() {
        if (!settled) onDiscard()
        settled = true
    }

    val isSettled: Boolean get() = settled
}

/**
 * Holds at most one [PendingWrite] and decides what settles it.
 *
 * Deliberately free of coroutines and of Compose's clock so the semantics can be unit-tested
 * without a composition — see `UndoTransactionTest`. Each method returns the write the caller
 * must now run (or null), rather than running it, for the same reason.
 */
class UndoQueue {
    var pending by mutableStateOf<PendingWrite?>(null)
        private set

    /** The [UndoHost]s showing this queue now. */
    private val hosts = HashSet<Any>()

    /**
     * [host] began showing this queue. Today and Regimen show ONE queue (the dose state is one per
     * family — `ui/DoseChecklist.kt`), and opening one from the other overlaps their two hosts for
     * the length of the navigation fade.
     */
    fun attachHost(host: Any) {
        hosts += host
    }

    /**
     * [host] stopped showing this queue. True when no other host still shows it, and only then
     * does leaving settle what is pending: while another screen shows the bar, the window — and its
     * Undo — carries on there.
     */
    fun detachHost(host: Any): Boolean {
        hosts -= host
        return hosts.isEmpty()
    }

    /**
     * Arm a write, returning any write this displaced.
     *
     * A second swipe ends the first one's window: the user has moved on, and holding both would
     * mean either dropping the earlier action or showing a bar that lies about which one Undo
     * would reach. So the displaced write commits now.
     */
    fun arm(next: PendingWrite): (suspend () -> Unit)? {
        val displaced = pending?.claim()
        pending = next
        return displaced
    }

    /** The user pressed Undo. Nothing is written, and nothing ever will be for this action. */
    fun undo() {
        pending?.discard()
        pending = null
    }

    /**
     * Whatever is pending settles now — the screen is going away or the app is being backgrounded.
     * (A timer settles only its own write, through the overload below.)
     *
     * Leaving the screen commits rather than cancels: the user swiped meaning to record a dose,
     * and silently dropping it because they navigated would lose real data. What ends is their
     * chance to undo, not their intent.
     */
    fun flush(): (suspend () -> Unit)? {
        val settle = pending?.claim()
        pending = null
        return settle
    }

    /**
     * [write]'s own window closed, and only its own. A timer or a dispose keyed on one write must
     * not reach whatever is pending by the time it runs: after a second swipe that is the NEW write,
     * and settling it here committed it on the next frame and took its undo bar away. A displaced
     * write was already claimed by [arm], so this returns null for it and leaves the new one armed.
     */
    fun flush(write: PendingWrite): (suspend () -> Unit)? {
        if (pending === write) pending = null
        return write.claim()
    }
}

/**
 * Runs [queue]'s timer and renders its bar. Emits nothing when no write is pending, so callers
 * pass it as a footer only while [UndoQueue.pending] is non-null (the footer draws a hairline
 * and a surface of its own, which an idle screen must not show).
 *
 * [commitScope] MUST outlive this screen — pass the activity-scoped `vm.viewModelScope`, never
 * `rememberCoroutineScope()`. All three paths that settle a write run on it, and all three would
 * otherwise be cancelled by the very event that triggers them: the timer's own
 * `LaunchedEffect` is torn down the moment `flush` clears `pending`, and the screen's scope is
 * cancelled as the user navigates away. Any of them would drop a dose the user asked to record,
 * silently and after telling them it was logged.
 *
 * The write settles on whichever of three things happens first: the five-second timer, the
 * screen leaving composition (`onDispose` — of the last screen showing [queue]), or the app being
 * backgrounded (`ON_STOP`) — the last one exists because Android can kill a *stopped* process
 * outright, and a stopped activity never disposes its composition, so without it a task-swipe or
 * memory pressure inside the window would leave the dose unsent until the app is next opened.
 */
@Composable
fun UndoHost(
    queue: UndoQueue,
    commitScope: CoroutineScope,
    modifier: Modifier = Modifier,
) {
    val current = queue.pending ?: return

    // The window. Keyed on the pending write so a second swipe restarts it rather than
    // inheriting the remainder of the last one's five seconds.
    LaunchedEffect(current) {
        delay(UNDO_WINDOW_MS)
        queue.flush(current)?.let { write -> commitScope.launch { write() } }
    }

    // Leaving the screen closes the window early, and commits whatever is pending by then — not
    // only the write this host last composed with: a second swipe and a back gesture landing in one
    // frame would otherwise leave the new write in a queue about to be forgotten. `claim` is
    // exactly-once, so this cannot double-write with the timer above. Keyed to the queue, so it
    // only runs when the host really leaves; a second swipe needs nothing here, because `arm` has
    // already claimed the write it displaced.
    //
    // Unless another host still shows the queue: Today's Due-now row opens the regimen inside a
    // dose's window, and the regimen's bar must still be able to undo it. The host that leaves
    // last settles; the one still showing the bar runs the window on.
    val host = remember { Any() }
    DisposableEffect(queue) {
        queue.attachHost(host)
        onDispose {
            if (queue.detachHost(host)) queue.flush()?.let { write -> commitScope.launch { write() } }
        }
    }

    // Backgrounding the app: Android can kill a stopped process outright, and this write is not
    // sent until it settles. `onDispose` above only fires if the screen
    // itself leaves composition, which does not happen on ON_STOP — the activity just stops with
    // the composition intact, so a dose the user swiped and was told was "taken" would wait,
    // unsent, for the next launch. Flush at ON_STOP too; `claim` being
    // exactly-once means this races the timer/dispose safely, same as they race each other.
    //
    // It is the ACTIVITY's stop that is watched, on the activity's own lifecycle. Inside the
    // navigation host the local owner is the SCREEN's back-stack entry, and navigation stops an
    // entry the moment it navigates away. That stop is not the app going to the background: the
    // screen leaving settles through `onDispose` above, or the screen it opened carries the window
    // on. Nor can the entry be relied on for the backgrounding that follows: the leaving screen
    // stays composed through the ~700 ms fade, its entry already stopped, so the app backgrounded
    // inside that fade stops the entry no second time — and a stopped activity's fade never
    // finishes, so `onDispose` does not run either. The local owner is watched too where it is not
    // a back-stack entry (outside the navigation host its stop IS the app's), or when there is no
    // activity at all; a stop seen on both settles once (`claim`).
    val lifecycleOwner = LocalLifecycleOwner.current
    val activity = LocalActivity.current as? LifecycleOwner
    DisposableEffect(queue, lifecycleOwner, activity) {
        val owners = listOfNotNull(
            activity,
            lifecycleOwner.takeIf { activity == null || it !is NavBackStackEntry },
        ).distinct()
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) queue.flush()?.let { write -> commitScope.launch { write() } }
        }
        owners.forEach { it.lifecycle.addObserver(observer) }
        onDispose { owners.forEach { it.lifecycle.removeObserver(observer) } }
    }

    Row(
        modifier
            .fillMaxWidth()
            .semantics { contentDescription = "${current.message}. Undo within five seconds." },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            current.message,
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurface,
            modifier = Modifier.weight(1f),
        )
        TextButton(onClick = { queue.undo() }) { Text("Undo") }
    }
}
