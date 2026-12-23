package com.dossiermd.ui

import androidx.compose.foundation.focusGroup
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.layout.layout
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.rememberLifecycleOwner
import com.dossiermd.data.DossierMDRepository
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

/** True for everything composed inside the shell while the app lock covers it. The lock screen
 *  itself, and anything it opens, reads false. */
internal val LocalAppLocked = staticCompositionLocalOf { false }

/** Whether the app lock covers a shell that is still in memory, for work that has no composition to
 *  ask: a read, a toast, opening another app. Never true on a cold start behind the lock. */
internal object HiddenShell {
    private val covered = MutableStateFlow(false)
    private var mounted = false

    val hidden: Boolean get() = covered.value

    /** Returns at the unlock, and also when the shell is removed (duress, sign-out): call it only from
     *  a composition's scope, which ends with the shell. */
    suspend fun awaitShown() { covered.first { !it } }

    /** The lock covers the shell now, without waiting for the next frame. */
    fun cover() { if (mounted) covered.value = true }

    internal fun mount(hidden: Boolean) { mounted = true; covered.value = hidden }
    internal fun unmount() { mounted = false; covered.value = false }
}

/** The signed-in screens. While [hidden] they keep their state (the back stack, the scroll
 *  position, typed text, an open dialog) and nothing else: they are not placed, so they draw nothing
 *  and take no touch, they have no semantics, they cannot take focus, and their lifecycle stops at
 *  CREATED, which stops polling, the live stream and the camera. Their dialogs, sheets and menus are
 *  windows of their own and follow [LocalAppLocked] (ui/design/AppWindows.kt). */
@Composable
internal fun LockableShell(hidden: Boolean, content: @Composable () -> Unit) {
    val focus = LocalFocusManager.current
    val keyboard = LocalSoftwareKeyboardController.current
    DisposableEffect(hidden) {
        HiddenShell.mount(hidden)
        if (hidden) {
            focus.clearFocus(force = true)
            keyboard?.hide()
        }
        onDispose { HiddenShell.unmount() }
    }
    val lifecycle = rememberLifecycleOwner(
        maxLifecycle = if (hidden) Lifecycle.State.CREATED else Lifecycle.State.RESUMED,
        parent = LocalLifecycleOwner.current,
    )
    CompositionLocalProvider(LocalAppLocked provides hidden, LocalLifecycleOwner provides lifecycle) {
        Box(if (hidden) CoveredByLock else Modifier) { content() }
    }
}

private val CoveredByLock = Modifier
    .layout { measurable, constraints ->
        // Measured, so lists keep their position, and never placed.
        val placeable = measurable.measure(constraints)
        layout(placeable.width, placeable.height) {}
    }
    .focusProperties { onEnter = { cancelFocusChange() } }
    .focusGroup()
    .clearAndSetSemantics {}

/** The login's generation as a key for secrets, one-time codes and step-up receipts. Unlike
 *  [com.dossiermd.data.TokenStore.formEpoch] it moves at an app lock and at the unlock, so what is
 *  keyed on it does not wait behind the lock screen. */
@Composable
internal fun sessionGeneration(repo: DossierMDRepository): Long? {
    val boundary by repo.tokens.sessionBoundary.collectAsState()
    // Read again whenever the boundary moves: the owner itself is not observable.
    return remember(repo, boundary) { repo.tokens.refreshOwner()?.generation }
}

/** The login's [com.dossiermd.data.TokenStore.formEpoch] as a key for typed text and unsent forms:
 *  an app lock and the unlock leave it alone. */
@Composable
internal fun formEpoch(repo: DossierMDRepository): Long {
    val epoch by repo.tokens.formEpoch.collectAsState()
    return epoch
}

/** State for a typed password or code: it empties when the app locks. Everything else waits for the
 *  unlock, also a result that is shown once: it may be the only copy of a new recovery phrase. */
@Composable
internal fun <T> rememberUntilLock(vararg keys: Any?, initial: () -> T): MutableState<T> {
    val state = remember(*keys) { mutableStateOf(initial()) }
    val locked = LocalAppLocked.current
    DisposableEffect(state, locked) {
        if (locked) state.value = initial()
        onDispose { }
    }
    return state
}

/** For the result of a system picker, which can come back while the app is locked: [use] waits for the
 *  unlock, because no request is sent behind the lock. */
@Composable
internal fun <T> afterUnlock(use: (T) -> Unit): (T) -> Unit {
    val scope = rememberCoroutineScope()
    val latest by rememberUpdatedState(use)
    return { result ->
        if (!HiddenShell.hidden) latest(result) else scope.launch {
            HiddenShell.awaitShown()
            latest(result)
        }
    }
}

/** A toast from a signed-in screen. It draws over every window, so not while the lock is up. */
internal fun android.widget.Toast.showUnlessLocked() { if (!HiddenShell.hidden) show() }
