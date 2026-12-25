package com.dossiermd.ui.design

import com.dossiermd.ui.FocusPresentation
import com.dossiermd.ui.routeFocusFallback
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.unit.dp
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.DialogShape
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint

/**
 * The one confirmation dialog.
 *
 * The gesture table in `android/CLAUDE.md` (UI conventions) leans on it: a swipe on a user-entered record "never deletes on its own — it reveals an
 * action that opens ConfirmDialog". This is that dialog.
 *
 * Several screens still hand-roll their own `AlertDialog` with a local `confirmDelete` state
 * (`CareTeamScreen`, `BreakGlassPanel`, `ApiKeysScreen`, and others). Those predate this and are
 * deliberately left alone — consolidating them is a sweep unrelated to the gestures, tracked as
 * an issue. New confirmations use this one.
 *
 * The button pair is an **outlined Cancel** beside a **filled confirm**, on
 * a 24dp card. [destructive] fills that confirm with the clay tint and keeps its label in the
 * surface foreground — a tone is a fill, never a text colour, and the earlier clay-on-card text
 * button was the one place high contrast still showed a colour.
 *
 * [typeToConfirm] adds the second gate the account-level deletes need: the confirm stays disabled
 * until the word is typed back exactly. [extraContent] renders between the body and that gate —
 * whole-family erasure uses it for the password (+TOTP) re-auth fields the frozen erase
 * contract requires; [confirmEnabled] lets a caller with such fields fold their own validity into
 * the same disabled state as the typed word, instead of a submit that silently does nothing.
 */
@Composable
fun ConfirmDialog(
    title: String,
    body: String,
    confirmLabel: String,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
    destructive: Boolean = false,
    dismissLabel: String = "Cancel",
    busy: Boolean = false,
    error: String? = null,
    typeToConfirm: String? = null,
    confirmEnabled: Boolean = true,
    extraContent: (@Composable () -> Unit)? = null,
    /** [extraContent] holds text fields: they need the same fixed width as the type-to-confirm box. */
    hasFields: Boolean = false,
) {
    val form = hasFields || typeToConfirm != null
    FocusPresentation { focusModifier ->
        val errorInView = remember { BringIntoViewRequester() }
        var typed by remember { mutableStateOf("") }
        val unlocked = (typeToConfirm == null || typed.trim() == typeToConfirm) && confirmEnabled
        AlertDialog(
            onDismissRequest = { if (!busy) onDismiss() },
            // Radix-style dialogs need a title for a screen reader to announce; the semantics here
            // give the whole dialog one name rather than leaving it to read as two loose strings.
            //
            // A type-to-confirm box makes this the same shape as a FormDialog, and brings the same
            // trap its KDoc records: a floating-label field inside a wrap-content dialog window
            // renegotiates its width forever (the composition never goes idle). Sizing the content
            // once settles it. A confirmation without the box keeps Material's own dialog width.
            modifier = focusModifier
                .semantics { contentDescription = "$title. $body" }
                .then(
                    if (form) {
                        Modifier.width(formDialogWidth(LocalConfiguration.current.screenWidthDp.dp))
                    } else {
                        Modifier
                    },
                ),
            properties = if (form) formDialogProperties(DialogProperties()) else DialogProperties(),
            shape = DialogShape,
            title = { Text(title, style = MaterialTheme.typography.headlineSmall, modifier = Modifier.routeFocusFallback()) },
            text = {
                // A long body at large text must scroll: the dialog bounds its height and would clip it.
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(body, style = MaterialTheme.typography.bodyMedium)
                    extraContent?.invoke()
                    if (typeToConfirm != null) {
                        Column(
                            Modifier
                                .fillMaxWidth()
                                .background(toneTint(Tone.CLAY), ControlShape)
                                .padding(12.dp),
                        ) {
                            OutlinedTextField(
                                value = typed,
                                onValueChange = { typed = it },
                                singleLine = true,
                                enabled = !busy,
                                label = { Text("Type $typeToConfirm to confirm") },
                                modifier = Modifier.fillMaxWidth().testTag("confirm-type-to-confirm"),
                            )
                        }
                    }
                    error?.let {
                        // Below a long body the refusal would go unseen, so it scrolls itself into view and is spoken.
                        LaunchedEffect(it) { errorInView.bringIntoView() }
                        Text(
                            it,
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodyMedium,
                            modifier = Modifier.bringIntoViewRequester(errorInView).semantics { liveRegion = LiveRegionMode.Polite },
                        )
                    }
                }
            },
            confirmButton = {
                Button(
                    enabled = !busy && unlocked,
                    onClick = { if (!busy && unlocked) onConfirm() },
                    colors = if (destructive) {
                        ButtonDefaults.buttonColors(
                            containerColor = toneTint(Tone.CLAY),
                            contentColor = MaterialTheme.colorScheme.onSurface,
                        )
                    } else {
                        ButtonDefaults.buttonColors()
                    },
                ) {
                    Text(if (busy) "$confirmLabel…" else confirmLabel)
                }
            },
            dismissButton = {
                OutlinedButton(enabled = !busy, onClick = onDismiss) { Text(dismissLabel) }
            },
        )
    }
}
