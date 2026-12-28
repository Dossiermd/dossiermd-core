package com.dossiermd.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.ui.unit.dp
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.dossiermd.ui.design.WriteError

/** Twin: iOS UI/FormActionMessage.swift. Local proposal editing remains available offline. */
internal fun networkFormBlockReason(offline: Boolean, localOnly: Boolean = false): String? =
    if (offline && !localOnly) "Saving needs a connection. Your draft stays here." else null

/** Keep the reason in the form's pinned action region; reuse the canonical announced error. */
@Composable
internal fun FormActionMessage(error: String?, blockedReason: String? = null, modifier: Modifier = Modifier,
    onRetry: (() -> Unit)? = null, retryEnabled: Boolean = true, failureRevision: Int = 0,
    retryLabel: String = "Retry",
    onStartNewAfterReview: (() -> Unit)? = null,
) {
    var reviewing by remember { mutableStateOf(false) }
    if (reviewing && onStartNewAfterReview != null) com.dossiermd.ui.design.ConfirmDialog(
        title = "Start a new entry?",
        body = "Check your saved history first. This entry may already have been saved. Starting again could create a duplicate.",
        confirmLabel = "Start new entry", dismissLabel = "Keep this entry",
        onConfirm = { reviewing = false; onStartNewAfterReview() },
        onDismiss = { reviewing = false },
    )
    if (error == null && blockedReason == null && onRetry == null && onStartNewAfterReview == null) return
    Column(modifier) {
        if (error != null) key(failureRevision) { WriteError(error) }
        else if (blockedReason != null) Text(
            blockedReason,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
        if (onRetry != null) TextButton(onClick = onRetry, enabled = retryEnabled,
            modifier = Modifier.heightIn(min = 48.dp)) { Text(retryLabel) }
        // A moved event saved nothing, so there is no history to check: the reset reads it again.
        val moved = error == EVENT_MOVED
        if (onStartNewAfterReview != null) TextButton(onClick = { if (moved) onStartNewAfterReview() else reviewing = true },
            modifier = Modifier.heightIn(min = 48.dp)) { Text(if (moved) "Refresh" else "Start a new entry") }
    }
}
