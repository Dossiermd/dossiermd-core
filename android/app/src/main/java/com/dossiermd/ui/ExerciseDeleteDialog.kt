package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.dossiermd.ui.design.FormDialog

/** Keep the selected entity and confirmation until its own DELETE is acknowledged. */
@Composable
internal fun ExerciseDeleteDialog(
    identity: Any,
    kind: String,
    description: String,
    delete: suspend () -> Unit,
    onDismiss: () -> Unit,
    onDeleted: () -> Unit,
) {
    val write = rememberFormWrite(identity)
    FormDialog(
        onDismissRequest = { if (!write.busy) onDismiss() },
        title = { Text("Delete $kind") },
        text = { Column(Modifier.verticalScroll(rememberScrollState())) {
            Text(description)
            write.error?.let { Text(if (it == VIEW_ONLY_MESSAGE) it else "Could not delete $kind. Try again.", color = MaterialTheme.colorScheme.error) }
        } },
        confirmButton = {
            TextButton(enabled = !write.busy, onClick = {
                write.run("Could not delete $kind. Try again.", write = delete, onSuccess = onDeleted)
            }) { Text(if (write.busy) "Deleting…" else "Delete") }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = onDismiss) { Text("Cancel") } },
    )
}
