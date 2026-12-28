package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberUpdatedState
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.dossiermd.data.Session

/** Stream-only lifecycle seam: reconnect after recovery without remounting the shell or
 * repeating detached foreground snapshot/health work. Callbacks allow lifecycle regression tests. */
@Composable
internal fun RecoveryStreamEffect(onStart: () -> Unit, onStop: () -> Unit) {
    val owner = LocalLifecycleOwner.current
    val start by rememberUpdatedState(onStart)
    val stop by rememberUpdatedState(onStop)
    DisposableEffect(owner, OfflineState.recoveryVersion) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_START -> start()
                Lifecycle.Event.ON_STOP -> stop()
                else -> Unit
            }
        }
        owner.lifecycle.addObserver(observer)
        onDispose { owner.lifecycle.removeObserver(observer); stop() }
    }
}

/** Automatic health sync on every return to the app, and as soon as the login's own person becomes
 *  known: a session opened without the family's key can't say whose readings they are. */
@Composable
internal fun AutoSyncHealthEffect(session: Session, sync: (Session) -> Unit) {
    val owner = LocalLifecycleOwner.current
    val live by rememberUpdatedState(session)
    val start by rememberUpdatedState(sync)
    DisposableEffect(owner, session.selfMemberId != null) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_START && live.selfMemberId != null) start(live)
        }
        owner.lifecycle.addObserver(observer)
        onDispose { owner.lifecycle.removeObserver(observer) }
    }
}
