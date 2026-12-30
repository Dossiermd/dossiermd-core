package com.dossiermd.ui.design

import android.view.View
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material3.AlertDialogDefaults
import androidx.compose.material3.BottomSheetDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.SheetState
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.PopupProperties
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.dossiermd.ui.LocalAppLocked

// The app's dialogs, sheets and menus. Each is a window ABOVE the activity, so the lock screen, which
// is drawn in the activity, cannot cover it. While the app is locked an open one is hidden with its
// content kept, one asked for behind the lock waits for the unlock, and a menu closes.
// `scripts/check_kotlin_sources.py` refuses the androidx originals anywhere else.

/** False for a window first asked for while the app is locked: it opens at the unlock. */
@Composable
private fun mayOpen(): Boolean {
    val locked = LocalAppLocked.current
    var opened by remember { mutableStateOf(!locked) }
    if (!locked && !opened) SideEffect { opened = true }
    return opened || !locked
}

/** Called INSIDE a window: hides that window, not its content's state, while the app is locked. */
@Composable
private fun HideWhileLocked() {
    val locked = LocalAppLocked.current
    val view = LocalView.current
    val focus = LocalFocusManager.current
    DisposableEffect(locked, view) {
        val window = view.rootView
        if (locked) {
            focus.clearFocus(force = true)
            window.visibility = View.GONE
        }
        onDispose { if (locked) window.visibility = View.VISIBLE }
    }
}

@Composable
fun Dialog(
    onDismissRequest: () -> Unit,
    properties: DialogProperties = DialogProperties(),
    content: @Composable () -> Unit,
) {
    if (!mayOpen()) return
    // A dialog's content otherwise reads the activity's lifecycle, which the lock does not stop.
    val lifecycle = LocalLifecycleOwner.current
    androidx.compose.ui.window.Dialog(onDismissRequest, properties) {
        HideWhileLocked()
        CompositionLocalProvider(LocalLifecycleOwner provides lifecycle, content = content)
    }
}

@Composable
fun AlertDialog(
    onDismissRequest: () -> Unit,
    confirmButton: @Composable () -> Unit,
    modifier: Modifier = Modifier,
    dismissButton: @Composable (() -> Unit)? = null,
    icon: @Composable (() -> Unit)? = null,
    title: @Composable (() -> Unit)? = null,
    text: @Composable (() -> Unit)? = null,
    shape: Shape = AlertDialogDefaults.shape,
    containerColor: Color = AlertDialogDefaults.containerColor,
    properties: DialogProperties = DialogProperties(),
) {
    if (!mayOpen()) return
    val lifecycle = LocalLifecycleOwner.current
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDismissRequest,
        confirmButton = { HideWhileLocked(); confirmButton() },
        modifier = modifier,
        dismissButton = dismissButton,
        icon = icon,
        title = title,
        // Stops the barcode camera with the screen that opened it.
        text = text?.let { body -> { CompositionLocalProvider(LocalLifecycleOwner provides lifecycle, content = body) } },
        shape = shape,
        containerColor = containerColor,
        properties = properties,
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DatePickerDialog(
    onDismissRequest: () -> Unit,
    confirmButton: @Composable () -> Unit,
    dismissButton: @Composable (() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    if (!mayOpen()) return
    androidx.compose.material3.DatePickerDialog(
        onDismissRequest = onDismissRequest,
        confirmButton = { HideWhileLocked(); confirmButton() },
        dismissButton = dismissButton,
        content = content,
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ModalBottomSheet(
    onDismissRequest: () -> Unit,
    modifier: Modifier = Modifier,
    sheetState: SheetState = rememberModalBottomSheetState(),
    shape: Shape = BottomSheetDefaults.ExpandedShape,
    containerColor: Color = BottomSheetDefaults.ContainerColor,
    scrimColor: Color = BottomSheetDefaults.ScrimColor,
    content: @Composable ColumnScope.() -> Unit,
) {
    if (!mayOpen()) return
    val lifecycle = LocalLifecycleOwner.current
    androidx.compose.material3.ModalBottomSheet(
        onDismissRequest = onDismissRequest,
        // Keeps the whole sheet below the status bar. Left to itself Material pads the content by the
        // part of the bar the sheet covers, so a sheet nearly as tall as the screen changes height as it
        // moves, which moves the place it settles at, and it bounces for ever.
        modifier = Modifier.statusBarsPadding().then(modifier),
        sheetState = sheetState,
        shape = shape,
        containerColor = containerColor,
        scrimColor = scrimColor,
    ) {
        HideWhileLocked()
        CompositionLocalProvider(LocalLifecycleOwner provides lifecycle) { content() }
    }
}

@Composable
fun DropdownMenu(
    expanded: Boolean,
    onDismissRequest: () -> Unit,
    modifier: Modifier = Modifier,
    properties: PopupProperties = PopupProperties(focusable = true),
    content: @Composable ColumnScope.() -> Unit,
) {
    // Not `expanded = false`, whose closing animation would play over the lock screen.
    if (LocalAppLocked.current) return
    androidx.compose.material3.DropdownMenu(
        expanded = expanded,
        onDismissRequest = onDismissRequest,
        modifier = modifier,
        properties = properties,
        content = content,
    )
}
