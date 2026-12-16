package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton

// Twins: web components/settings/SettingsDraftGuard.tsx ↔ iOS UI/SettingsDraftGuard.swift.
// Bound to one mounted account/family, never saved to disk or the navigation saved-state store.
// The shell and Settings share this guard for voluntary exits; forced session retirement never waits.
internal class SettingsDraftGuard {
    var dirty by mutableStateOf(false)
    var changedElsewhere by mutableStateOf(false)
    var pending by mutableStateOf<(() -> Unit)?>(null); private set
    fun requestLeave(action: () -> Unit) { if (dirty) pending = action else action() }
    fun stay() { pending = null }
    fun clear() { dirty = false; changedElsewhere = false; pending = null }
    fun discardAndLeave() { val action = pending; clear(); action?.invoke() }
}

@Composable
internal fun SettingsDraftPrompt(guard: SettingsDraftGuard) {
    if (guard.pending != null) AlertDialog(
        onDismissRequest = guard::stay,
        title = { Text("Unsaved changes") },
        text = { Text("Leave Settings and discard your changes?") },
        confirmButton = { TextButton(onClick = guard::discardAndLeave) { Text("Discard changes") } },
        dismissButton = { TextButton(onClick = guard::stay) { Text("Keep editing") } },
    )
}
