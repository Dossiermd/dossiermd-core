package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

import kotlinx.coroutines.ensureActive

/** Mirrors web viewerKind and iOS email classification; content is shown only as plain text. */
fun DocumentOut.isEmail(): Boolean =
    content_type.substringBefore(';').trim().equals("message/rfc822", ignoreCase = true) ||
        filename.endsWith(".eml", ignoreCase = true)

private sealed class EmailState {
    data object Loading : EmailState()
    data object Unsupported : EmailState()
    data object Failed : EmailState()
    data class Ready(val text: String) : EmailState()
}

/**
 * Inline email viewer — the Android mirror of the web email preview. Downloads the
 * decrypted bytes, parses the plain text off the main thread, and shows it scrollable. If
 * it can't be previewed as email it calls [onUnsupported] so the caller falls back to the
 * system download/intent path.
 */
@Composable
fun EmailViewer(
    repo: DossierMDRepository,
    familyId: String,
    doc: DocumentOut,
    onDismiss: () -> Unit,
    onUnsupported: () -> Unit,
    fallbackError: String? = null,
    onReadFailure: (Throwable) -> Unit = {},
    accountId: String? = null,
) = androidx.compose.runtime.key(repo, accountId, familyId, doc.id) {
    var state by remember { mutableStateOf<EmailState>(EmailState.Loading) }

    var retry by remember { mutableStateOf(0) }
    LaunchedEffect(doc.id, retry) {
        state = EmailState.Loading
        try {
            // A whole document: bounded like one ([boundedDocumentRead]). Unbounded, a link
            // trickling bytes held this spinner for as long as it lasted.
            val outcome = boundedDocumentRead { documentBytes(repo, familyId, doc) }
            outcome.exceptionOrNull()?.let(onReadFailure)
            val bytes = outcome.getOrThrow()
            val text = if (classifyStoredFile(doc.filename, doc.content_type, bytes.copyOfRange(0, minOf(bytes.size, FILE_SIGNATURE_BYTES))).previewKind != "email") null else withContext(Dispatchers.Default) {
                val owner = kotlinx.coroutines.currentCoroutineContext()
                emailPreviewText(parseEmail(String(bytes, Charsets.UTF_8)) { owner.ensureActive() }).ifBlank { null }
            }
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            if (text == null) { state = EmailState.Unsupported }
            else state = EmailState.Ready(text)
        } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
        catch (_: Exception) { state = EmailState.Failed }
    }

    Dialog(onDismissRequest = onDismiss) {
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(doc.displayName, style = MaterialTheme.typography.titleMedium)
                fallbackError?.let { WriteError(it) }
                when (val s = state) {
                    EmailState.Failed -> { Text("Couldn't load this document."); TextButton(onClick = { retry++ }) { Text("Retry") } }
                    EmailState.Unsupported -> { Text(UNSUPPORTED_PREVIEW_COPY); TextButton(onClick = onUnsupported, enabled = isFileServable(doc.scan_status)) { Text("Save or share original") } }
                    is EmailState.Loading -> SectionLoading()
                    is EmailState.Ready -> Text(
                        s.text,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(max = 480.dp)
                            .verticalScroll(rememberScrollState()),
                    )
                }
                TextButton(onClick = onDismiss, modifier = Modifier.align(androidx.compose.ui.Alignment.End)) {
                    Text("Close")
                }
            }
        }
    }
}
