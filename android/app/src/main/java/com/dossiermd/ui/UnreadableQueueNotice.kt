package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_MESSAGE
import com.dossiermd.data.offline.QueueDamage
import com.dossiermd.data.offline.UnreadableEntry
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// TWIN: iOS UI/UnreadableQueueNotice.swift. Every string is byte-identical.
internal const val DISCARD_UNREADABLE = "Discard unreadable entries"
internal const val DISCARD_UNREADABLE_TITLE = "Discard unreadable entries?"
internal const val DISCARD_UNREADABLE_FAILED = "Couldn't discard the unreadable entries. Try again."

internal fun unreadableEntriesLine(count: Int): String =
    if (count == 1) "1 entry waiting to be sent can't be read by this app. It is kept."
    else "$count entries waiting to be sent can't be read by this app. They are kept."

/** What the person agrees to lose, said before anything is deleted. "May": the queue also holds an
 *  entry whose answer was lost, or that DossierMD accepted a moment ago, and unreadable ones can't say. */
internal fun discardUnreadableBody(damage: QueueDamage): String = when (damage) {
    QueueDamage.ENTRIES -> "These entries were waiting to be sent, and DossierMD may never have received them. " +
        "Discarding deletes them from this device, and they can't be recovered. Entries that can be read stay. " +
        CHECK_HISTORY_FIRST
    QueueDamage.FILE -> "$DISCARD_ALL_UNREADABLE $CHECK_HISTORY_FIRST"
    // Android only: the key that no longer opens also sealed the journal drafts.
    QueueDamage.KEY -> "$DISCARD_ALL_UNREADABLE Journal words you haven't saved yet are lost too. $CHECK_HISTORY_FIRST"
}

private const val DISCARD_ALL_UNREADABLE =
    "The entries on this device were waiting to be sent, and DossierMD may never have received them. " +
        "Discarding deletes all of them from this device, and they can't be recovered."
private const val CHECK_HISTORY_FIRST = "Check your saved history before you enter any of them again."

/** "Measurement · 3 Sep 2026 09:41", from what the entry still says about itself. */
internal fun unreadableEntryLabel(entry: UnreadableEntry): String = listOfNotNull(
    entry.kind?.replace('_', ' ')?.replaceFirstChar { it.uppercase() } ?: "Entry",
    entry.capturedAtEpochMs?.let(::fmtInstant),
).joinToString(" · ")

/**
 * Entries waiting to be sent that cannot be read, online and offline alike: the one line saying they
 * are kept, and, only when they can never be read again ([QueuedWrites.damage]), the way to discard
 * them. A phone that is still locked or a key store that did not answer shows the line alone.
 */
@Composable
internal fun UnreadableQueueNotice(queue: OfflineQueue?, writes: QueuedWrites) {
    if (queue == null || (!writes.cannotOpen && writes.unreadable.isEmpty())) return
    val scope = rememberCoroutineScope()
    // What the open dialog named; the discard deletes nothing else.
    var confirming by remember(queue) { mutableStateOf<QueueDamage?>(null) }
    var failed by remember(queue) { mutableStateOf(false) }
    Surface(color = toneTint(Tone.OCHRE)) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 10.dp).testTag("unreadable-queue")) {
            Text(
                if (writes.cannotOpen) QUEUE_CANNOT_OPEN_MESSAGE else unreadableEntriesLine(writes.unreadable.size),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurface,
            )
            if (failed) FormActionMessage(error = DISCARD_UNREADABLE_FAILED)
            if (writes.damage != null) TextButton(onClick = { failed = false; confirming = writes.damage }) { Text(DISCARD_UNREADABLE) }
        }
    }
    confirming?.let { damage ->
        ConfirmDialog(
            title = DISCARD_UNREADABLE_TITLE,
            body = discardUnreadableBody(damage),
            confirmLabel = "Discard",
            destructive = true,
            onConfirm = {
                confirming = null
                scope.launch {
                    // False means the damage is no longer there: nothing was deleted, and the notice reads again.
                    runCatching { withContext(Dispatchers.IO) { queue.discardUnreadable(damage) } }.onFailure {
                        if (it is kotlinx.coroutines.CancellationException) throw it
                        failed = true
                    }
                }
            },
            onDismiss = { confirming = null },
            extraContent = if (damage != QueueDamage.ENTRIES) null else ({
                Column { writes.unreadable.forEach { MutedText(unreadableEntryLabel(it)) } }
            }),
        )
    }
}
