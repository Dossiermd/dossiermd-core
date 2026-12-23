package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.TextButton
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.FormDialog
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.dossiermd.data.ErasureRequestOut
import kotlinx.coroutines.delay

// TWIN: web/src/lib/erasure.ts — keep the copy, poll interval and completion rule identical.
object ErasureCopy {
    const val DELETING = "Deleting…"
    const val DELETED = "Deleted"
    const val CLOSED = "Your account is closed. Deletion finishes within minutes."
    const val NOT_REACHED = "Copies you downloaded, and emails already sent, aren't affected."
    const val NO_OWNER_LEFT = "This family would be left without an owner. Read the warning, then confirm again."
}

/** Said before the only owner leaves a family where nobody else can become one yet. */
fun noOwnerWarning(family: String): String =
    "$family will have no owner once you leave, because nobody else in it can become one yet. Nobody will be able " +
        "to delete it or make someone an owner. If you invited someone, ask them to confirm their email address " +
        "first, then choose them as the new owner here."

const val ERASURE_POLL_MS = 3000L

fun erasureDone(status: String): Boolean = status == "completed"

@Composable
fun ErasureStatusCard(requestId: String, load: suspend (String) -> ErasureRequestOut) {
    ErasureStatusCard(requestId, onCompleted = {}, load = load)
}

@Composable
internal fun ErasureStatusCard(
    requestId: String,
    onCompleted: () -> Unit,
    load: suspend (String) -> ErasureRequestOut,
) {
    var done by remember(requestId) { mutableStateOf(false) }
    val completedCallback by rememberUpdatedState(onCompleted)
    LaunchedEffect(requestId) {
        while (!done) {
            // An unreachable status is still pending. boundedRead preserves cancellation when
            // the card closes and bounds each attempt so the next poll can retry.
            done = boundedRead { load(requestId) }.getOrNull()?.let { erasureDone(it.status) } == true
            if (done) completedCallback() else delay(ERASURE_POLL_MS)
        }
    }
    SectionCard {
        Text(
            if (done) ErasureCopy.DELETED else ErasureCopy.DELETING,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
    }
}

// TWIN: iOS UI/ErasureStatus.swift. Family and person deletion share this receipt.
@Composable
internal fun ErasureStatusDialog(
    requestId: String,
    pendingTitle: String,
    completedTitle: String,
    load: suspend (String) -> ErasureRequestOut,
    onDismiss: (Boolean) -> Unit,
) {
    var completed by remember(requestId) { mutableStateOf(false) }
    val dismiss = { onDismiss(completed) }
    FormDialog(
        onDismissRequest = dismiss,
        title = { Text(if (completed) completedTitle else pendingTitle) },
        confirmButton = { TextButton(onClick = dismiss) { Text(if (completed) "Done" else "Close") } },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                ErasureStatusCard(requestId, onCompleted = { completed = true }, load = load)
                MutedText(ErasureCopy.NOT_REACHED)
            }
        },
    )
}
