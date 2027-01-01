package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.design.EditorDialog
import com.dossiermd.ui.design.EditorPresentation
import com.dossiermd.ui.design.LocalFormChanged

/**
 * A form, a list of choices or the details of a record: a pull-up sheet, or a full [page] for a long
 * form. A short question stays a centred [com.dossiermd.ui.design.FormDialog] or `ConfirmDialog`.
 *
 * A swipe is easy to make by accident, so closing asks first once something was typed, picked or switched. It does not ask
 * while [write] holds a save whose answer never arrived (the form's own [leaveGuard] asks that), nor
 * without [asksToDiscard]: nothing is lost by closing. While [busy] the form stays.
 */
@Composable
internal fun FormSheet(
    onDismissRequest: () -> Unit,
    confirmButton: @Composable () -> Unit,
    title: @Composable () -> Unit,
    text: @Composable () -> Unit,
    dismissButton: (@Composable () -> Unit)? = null,
    page: Boolean = false,
    write: FormWriteState? = null,
    busy: Boolean = write?.busy == true,
    asksToDiscard: Boolean = true,
    /** Clears a draft that outlives the form, so that what was discarded is not there next time. */
    onDiscard: (() -> Unit)? = null,
    /** On a [page] of several steps: where its back arrow and the back gesture lead instead of out. */
    onBack: (() -> Unit)? = null,
    /** Only a page has window policies, such as one that refuses screenshots. */
    properties: DialogProperties = DialogProperties(),
) {
    var changed by remember { mutableStateOf(false) }
    EditorDialog(
        presentation = if (page) EditorPresentation.Page else EditorPresentation.Sheet,
        onDismissRequest = { if (!busy) onDismissRequest() },
        confirmButton = confirmButton,
        dismissButton = dismissButton,
        title = title,
        text = { CompositionLocalProvider(LocalFormChanged provides { changed = true }, content = text) },
        properties = properties,
        dirty = changed && !busy && asksToDiscard && write?.unconfirmed != true,
        // A refused save goes too, or the next one would open on its error and its values.
        onDiscard = { write?.clear(); onDiscard?.invoke() },
        onBack = onBack?.let { back -> { if (!busy) back() } },
    )
}
