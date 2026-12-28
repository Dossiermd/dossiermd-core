package com.dossiermd.ui.design

import com.dossiermd.ui.FocusPresentation
import com.dossiermd.ui.routeFocusFallback
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint

/**
 * The entry archetype's shared chrome: Close/title/person, scrolling form, pinned action.
 *
 * **Dismissal asks once there is something to lose.** `android/CLAUDE.md` (UI conventions) states it for the whole
 * app — "if any field has content, dismissal asks and offers to keep the draft" — and until now the
 * workout editor was the only flow that honoured it, so every other page dropped typed values on a
 * back press without a word. A caller that can say whether its form holds anything passes [dirty];
 * the ✕ and system back then route through one guard, and "Keep editing" returns to the form with
 * everything still on screen. A caller that passes nothing behaves exactly as before.
 *
 * [onDiscard] is the caller's chance to clean up what it parked elsewhere (a stored draft, a picked
 * file) before the page closes; the page always calls [onDismiss] afterwards, so a caller never has
 * to close itself twice.
 *
 * The remaining slots are the parts of the drawn page the component could not express: [intro] is
 * the destination-style sentence under the title, [receipt] is the in-place confirmation
 * a queued write leaves behind (the page says what happened rather than closing into
 * silence), [secondary] is the action beside or beneath the primary (Cancel, or
 * "Say again"), and [footnote] is the quiet line under the footer ("Encrypted on save · …").
 */
@Composable
fun EntryPage(
    title: @Composable () -> Unit,
    onDismiss: () -> Unit,
    busy: Boolean,
    person: (@Composable () -> Unit)? = null,
    modifier: Modifier = Modifier,
    dirty: Boolean = false,
    onDiscard: (() -> Unit)? = null,
    intro: String? = null,
    receipt: String? = null,
    footnote: String? = null,
    secondary: (@Composable ColumnScope.() -> Unit)? = null,
    footer: @Composable ColumnScope.() -> Unit,
    content: @Composable ColumnScope.() -> Unit,
) {
    FocusPresentation { focusModifier ->
        var confirmDiscard by remember { mutableStateOf(false) }
        // One close path for the ✕ and for system back, so the two can never disagree about the draft.
        val requestClose: () -> Unit = {
            if (!busy) {
                if (dirty) confirmDiscard = true else onDismiss()
            }
        }
        // Busy blocks back for the same reason it disables the ✕: a write is in flight and the page is
        // the only place its error can be shown.
        BackHandler(enabled = !busy, onBack = requestClose)
        DossierScreen(
            modifier = modifier.then(focusModifier).testTag("entry-page"),
            containerColor = MaterialTheme.colorScheme.surface,
            header = {
                Column(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface)) {
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        IconButton(enabled = !busy, onClick = requestClose) {
                            Icon(Icons.Outlined.Close, contentDescription = "Close")
                        }
                        Box(Modifier.weight(1f).routeFocusFallback()) {
                            ProvideTextStyle(MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold), title)
                        }
                        person?.invoke()
                    }
                    if (intro != null) {
                        Text(
                            intro,
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(start = Space.gutter, end = Space.gutter, bottom = 10.dp),
                        )
                    }
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                }
            },
            footer = {
                Column(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface).testTag("entry-footer")) {
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    Column(
                        Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 12.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        if (receipt != null) {
                            // Ochre is the queued-write tone everywhere else in the app, and the
                            // receipt stays in place rather than riding a toast the page has already
                            // closed over.
                            Text(
                                receipt,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurface,
                                textAlign = TextAlign.Center,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .testTag("entry-receipt")
                                    .background(toneTint(Tone.OCHRE), ControlShape)
                                    .padding(horizontal = 12.dp, vertical = 8.dp),
                            )
                        }
                        footer()
                        secondary?.invoke(this)
                        if (footnote != null) {
                            Text(
                                footnote,
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                textAlign = TextAlign.Center,
                            )
                        }
                    }
                }
            },
            contentSpacing = 14.dp,
            content = content,
        )
        if (confirmDiscard) {
            DiscardEntryDialog(
                onDiscard = {
                    confirmDiscard = false
                    onDiscard?.invoke()
                    onDismiss()
                },
                onKeep = { confirmDiscard = false },
            )
        }
    }
}

/** The question before an entry that was not saved is dropped. TWIN: iOS AddFoodDialog. */
@Composable
fun DiscardEntryDialog(onDiscard: () -> Unit, onKeep: () -> Unit) = ConfirmDialog(
    title = "Discard this entry?",
    body = "Nothing here has been saved yet. Keep editing to come back to it, or discard what you have typed.",
    confirmLabel = "Discard",
    onConfirm = onDiscard,
    onDismiss = onKeep,
    destructive = true,
    dismissLabel = "Keep editing",
)

/**
 * Existing canonical forms keep their owner/lifetime while occupying a full page.
 *
 * It forwards [dirty] and the rest of the entry slots to [EntryPage], so a form hosted in this
 * window guards its draft exactly as a route-hosted one does: the `BackHandler` inside the page
 * registers on the dialog's own dispatcher and is added after the dialog's, so it answers first.
 */
@Composable
fun FullPageForm(
    onDismissRequest: () -> Unit,
    busy: Boolean,
    title: @Composable () -> Unit,
    person: (@Composable () -> Unit)? = null,
    dirty: Boolean = false,
    onDiscard: (() -> Unit)? = null,
    intro: String? = null,
    receipt: String? = null,
    footnote: String? = null,
    secondary: (@Composable ColumnScope.() -> Unit)? = null,
    confirmButton: @Composable () -> Unit,
    text: @Composable () -> Unit,
) {
    // The presentation boundary sits OUTSIDE the Dialog: its window composes a frame after the
    // opener, too late to claim a chained transfer (QuickDose → Add a new medication) before the
    // opener's disposal expires it. The EntryPage's own presentation inside the window is then
    // this one's structural child, so its confirmations still return within the page.
    FocusPresentation { _ ->
        Dialog(
            onDismissRequest = { if (!busy) onDismissRequest() },
            properties = DialogProperties(usePlatformDefaultWidth = false, dismissOnBackPress = !busy, dismissOnClickOutside = false),
        ) {
            EntryPage(
                title = title,
                onDismiss = onDismissRequest,
                busy = busy,
                person = person,
                modifier = Modifier.imePadding(),
                dirty = dirty,
                onDiscard = onDiscard,
                intro = intro,
                receipt = receipt,
                footnote = footnote,
                secondary = secondary,
                footer = { confirmButton() },
            ) {
                text()
            }
        }
    }
}
