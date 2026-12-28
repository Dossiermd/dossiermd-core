package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.TextButton

/** Mandatory account-wide acknowledgement; twin of web/components/DisclaimerGate.tsx.
 * Full clinical wording is intentionally retained. Only the server receipt closes the gate.
 */
@Composable
internal fun DisclaimerGate(vm: MainViewModel) {
    val session = (vm.auth as? AuthState.LoggedIn)?.session ?: return
    if (session.me.disclaimer_acknowledged_at != null) return
    // Signing out here deletes the offline vault and any queued writes exactly like every other
    // sign-out entry point, so it goes through the same counted confirmation — this used
    // to call vm.logout() straight from the button, with no warning at all.
    val signOutQueue = remember(vm) { runCatching { vm.repo.offlineQueue() }.getOrNull() }
    val queued = rememberQueuedWriteCount(signOutQueue)
    var confirmSignOut by remember { mutableStateOf(false) }
    if (confirmSignOut) {
        SignOutConfirmDialog(
            vm = vm,
            queued = queued,
            onDismiss = { confirmSignOut = false },
            onConfirm = { vm.logout() },
        )
    }
    key(session.me.id) {
        DisclaimerDialog(
            userId = session.me.id,
            // Not read yet, or unreadable, is treated like "something might be lost": confirm
            // rather than silently sign out over an unknown count (QueuedWriteCount.needsSignOutConfirm).
            onSignOut = { if (queued.needsSignOutConfirm) confirmSignOut = true else vm.logout() },
            acknowledge = { vm.acknowledgeDisclaimer(session.me.id) },
        )
    }
}

/**
 * [onSignOut] is not a courtesy: the gate is non-dismissable and only a SERVER receipt closes it,
 * so a user who reopens the app on a plane — or behind a captive portal — is otherwise stuck on a
 * dialog with one disabled-in-practice button and no way out of their own account.
 */
@Composable
internal fun DisclaimerDialog(
    userId: String,
    onSignOut: () -> Unit = {},
    acknowledge: suspend () -> Unit,
) {
    var agreed by rememberSaveable(userId) { mutableStateOf(false) }
    val write = rememberFormWrite(userId)
    val offline = OfflineState.offline
    FormDialog(
        onDismissRequest = {},
        properties = DialogProperties(dismissOnBackPress = false, dismissOnClickOutside = false),
        title = { Text("Before you start") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                Text(
                    "DossierMD is a personal health record-keeping tool. It is not a medical " +
                        "device and does not provide medical advice, diagnosis, or treatment. " +
                        "Reference ranges, categories, risk indicators, and screening scores are " +
                        "informational only and are not a substitute for professional care. Always " +
                        "consult a qualified healthcare professional for any medical decision, and " +
                        "contact your local emergency number in an emergency.",
                    style = MaterialTheme.typography.bodyMedium,
                )
                Row(
                    Modifier.fillMaxWidth().toggleable(agreed, enabled = !write.busy, role = Role.Checkbox) { agreed = it },
                    verticalAlignment = Alignment.Top,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Checkbox(checked = agreed, onCheckedChange = null, enabled = !write.busy)
                    Text(
                        "I understand DossierMD does not provide medical advice and is not a " +
                            "substitute for professional care.",
                        Modifier.weight(1f).padding(vertical = 8.dp),
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
                if (offline) {
                    Text(
                        "You're offline. Recording this needs a connection, so it will not go " +
                            "through until you are back on. You can sign out instead.",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
                write.error?.let { Text("Your acknowledgement could not be confirmed. $it", color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium) }
            }
        },
        confirmButton = {
            Button(
                enabled = agreed && !write.busy,
                onClick = { write.run("Could not save your acknowledgement. Please try again.", acknowledge, {}) },
            ) { Text(if (write.busy) "Saving…" else "I understand — continue") }
        },
        dismissButton = {
            TextButton(enabled = !write.busy, onClick = onSignOut) { Text("Sign out") }
        },
    )
}
