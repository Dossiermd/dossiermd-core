package com.dossiermd.ui.design

import com.dossiermd.ui.FocusPresentation
import com.dossiermd.ui.routeFocusFallback
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.theme.SheetShape
import com.dossiermd.ui.theme.Space
import kotlinx.coroutines.launch

enum class EditorPresentation { Sheet, Page }

/**
 * The editor archetype: a bottom sheet for editing a record reached from a row, a full
 * page for the forms a list owns.
 *
 * **Sheet is a real `ModalBottomSheet`.** It used to be a `Dialog` holding a bottom-aligned
 * `Surface`, which looked like a sheet and behaved like nothing: no drag handle, no swipe, no scrim
 * gesture — while the add sheet two files away was the genuine article. `android/CLAUDE.md` (UI conventions) gives
 * a sheet two dismissal gestures, so it had to become one, and the app now has one sheet
 * implementation rather than three.
 *
 * **Dismissal asks once there is something to lose** ([dirty]): the handle, the scrim and back all
 * arrive at `onDismissRequest`, where a dirty sheet raises the discard confirmation and slides
 * itself back up instead of closing. "Keep editing" returns to the form with the values intact.
 *
 * The footer stays pinned while the body scrolls — that is the one deliberate departure from the
 * drawing, which puts the actions at the end of the content: these forms run past a phone's height
 * at a 2× font scale, and the save action must not be something you scroll to find.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun EditorDialog(
    presentation: EditorPresentation,
    onDismissRequest: () -> Unit,
    confirmButton: @Composable () -> Unit,
    dismissButton: (@Composable () -> Unit)? = null,
    title: @Composable () -> Unit,
    text: @Composable () -> Unit,
    properties: DialogProperties = DialogProperties(),
    sheetMaxHeightFraction: Float = .9f,
    dirty: Boolean = false,
    onDiscard: (() -> Unit)? = null,
    /** A page's earlier step: its back arrow and the back gesture go there instead of closing. */
    onBack: (() -> Unit)? = null,
    intro: String? = null,
) {
    FocusPresentation { focusModifier ->
        var confirmDiscard by remember { mutableStateOf(false) }
        val page = presentation == EditorPresentation.Page
        val discard = {
            confirmDiscard = false
            onDiscard?.invoke()
            onDismissRequest()
        }

        if (page) {
            Dialog(onDismissRequest = onDismissRequest, properties = formDialogProperties(properties)) {
                BoxWithConstraints(Modifier.fillMaxSize().imePadding(), contentAlignment = Alignment.BottomCenter) {
                    val requestClose: () -> Unit = { if (dirty) confirmDiscard = true else onDismissRequest() }
                    // The dialog's own back callback is added first and would dismiss without asking;
                    // this one is added later, so it answers first — while still honouring a caller
                    // that asked for back to do nothing at all.
                    BackHandler(enabled = properties.dismissOnBackPress, onBack = onBack ?: requestClose)
                    Surface(
                        modifier = focusModifier.testTag("editor-surface").widthIn(max = maxWidth).fillMaxWidth().fillMaxHeight(),
                        shape = RectangleShape,
                        color = MaterialTheme.colorScheme.surface,
                    ) {
                        EditorFrame(
                            page = true,
                            intro = intro,
                            // No arrow where back does nothing, such as beside a key shown once.
                            onBack = (onBack ?: requestClose).takeIf { properties.dismissOnBackPress },
                            title = title,
                            text = text,
                            confirmButton = confirmButton,
                            dismissButton = dismissButton,
                        )
                    }
                }
            }
        } else {
            val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
            val scope = rememberCoroutineScope()
            ModalBottomSheet(
                modifier = focusModifier,
                onDismissRequest = {
                    if (dirty) confirmDiscard = true else onDismissRequest()
                    // The gesture has already swept the sheet away; bring it back so "Keep editing"
                    // has a form to return to, and so does a caller that refused to close.
                    scope.launch { sheetState.show() }
                },
                sheetState = sheetState,
                shape = SheetShape,
                containerColor = MaterialTheme.colorScheme.surface,
            ) {
                BoxWithConstraints(Modifier.fillMaxWidth().imePadding()) {
                    EditorFrame(
                        page = false,
                        intro = intro,
                        onBack = null,
                        modifier = Modifier.heightIn(max = maxHeight * sheetMaxHeightFraction.coerceIn(.4f, .95f)),
                        title = title,
                        text = text,
                        confirmButton = confirmButton,
                        dismissButton = dismissButton,
                    )
                }
            }
        }

        if (confirmDiscard) {
            ConfirmDialog(
                title = "Discard your changes?",
                body = "Nothing here has been saved yet. Keep editing to come back to it, or discard what you have typed.",
                confirmLabel = "Discard",
                onConfirm = discard,
                onDismiss = { confirmDiscard = false },
                destructive = true,
                dismissLabel = "Keep editing",
            )
        }
    }
}

/** Heading, hairline, scrolling body, pinned actions — the same three regions in both framings. */
@Composable
private fun EditorFrame(
    page: Boolean,
    intro: String?,
    onBack: (() -> Unit)?,
    title: @Composable () -> Unit,
    text: @Composable () -> Unit,
    confirmButton: @Composable () -> Unit,
    dismissButton: (@Composable () -> Unit)?,
    modifier: Modifier = Modifier,
) {
    Column(modifier.fillMaxWidth().then(if (page) Modifier else Modifier.testTag("editor-surface"))) {
        // A page spends one line on Back and its title; a sheet has no Back.
        Column(Modifier.fillMaxWidth().padding(vertical = if (page) 6.dp else Space.gutter)) {
            Row(
                Modifier.fillMaxWidth().heightIn(min = if (page) 48.dp else 0.dp)
                    .padding(start = if (onBack != null) Space.gutter - 12.dp else Space.gutter, end = Space.gutter),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (onBack != null) {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Outlined.ArrowBack, contentDescription = "Back")
                    }
                }
                SheetHeader(Modifier.weight(1f)) { Box(Modifier.routeFocusFallback()) { title() } }
            }
            if (intro != null) {
                Text(
                    intro,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(start = Space.gutter, end = Space.gutter, top = 4.dp, bottom = if (page) 6.dp else 0.dp),
                )
            }
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        Box(
            Modifier.testTag("editor-body").weight(1f, fill = page).fillMaxWidth()
                .background(if (page) MaterialTheme.colorScheme.background else MaterialTheme.colorScheme.surface)
                .padding(Space.gutter),
        ) {
            ProvideTextStyle(MaterialTheme.typography.bodyMedium, text)
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        EditorFooter(
            Modifier.testTag("editor-footer").fillMaxWidth().padding(horizontal = Space.gutter, vertical = 12.dp),
            confirmButton, dismissButton,
        )
    }
}

/** The main action fills the line beside the other one, wrapping if it must. Where it would have to
 *  break a word, at a large text size, they stand under each other at full width. */
@Composable
private fun EditorFooter(modifier: Modifier, confirm: @Composable () -> Unit, dismiss: (@Composable () -> Unit)?) {
    Layout(
        modifier = modifier,
        content = {
            Box(propagateMinConstraints = true) { confirm() }
            if (dismiss != null) Box(propagateMinConstraints = true) { dismiss() }
        },
    ) { parts, constraints ->
        val width = constraints.maxWidth
        val gap = 8.dp.roundToPx()
        val loose = constraints.copy(minWidth = 0, minHeight = 0)
        val other = parts.getOrNull(1)
        val beside = other?.maxIntrinsicWidth(constraints.maxHeight) ?: 0
        val stacked = other != null && parts[0].minIntrinsicWidth(constraints.maxHeight) + gap + beside > width
        if (stacked) {
            val placed = parts.map { it.measure(loose.copy(minWidth = width)) }
            layout(width, placed.sumOf { it.height } + gap) {
                placed[0].place(0, 0)
                placed[1].place(0, placed[0].height + gap)
            }
        } else {
            val second = other?.measure(loose)
            val room = width - (second?.let { it.width + gap } ?: 0)
            val first = parts[0].measure(loose.copy(minWidth = room, maxWidth = room))
            val height = maxOf(first.height, second?.height ?: 0)
            layout(width, height) {
                first.placeRelative(0, height - first.height)
                second?.placeRelative(width - second.width, height - second.height)
            }
        }
    }
}
