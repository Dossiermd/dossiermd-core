package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import okhttp3.ResponseBody

/** Default Open keeps PDFs and images in the canonical actionless renderer; external handoff is explicit. */
@Composable
internal fun DocumentOpenDialog(
    repo: DossierMDRepository,
    familyId: String,
    doc: DocumentOut,
    onDismiss: () -> Unit,
    load: (suspend () -> ResponseBody)? = null,
    onReadFailure: (Throwable) -> Unit = {},
    /** An Inbox attachment: the server serves it only under the Inbox's own drop/scan policy, so
     *  it is approved without being a stored document — it has no document scan verdict, and the
     *  caller must not invent one on its placeholder [doc]. */
    inboundApproved: Boolean = false,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    Dialog(onDismissRequest = onDismiss) {
        Surface(shape = MaterialTheme.shapes.large) {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(16.dp)) {
                Text(doc.displayName, style = MaterialTheme.typography.titleMedium)
                if (hasDocumentPreview(doc)) {
                    DocumentPreview(repo, "", familyId, doc, onReadFailure = onReadFailure, autoLoad = true, load = load, inboundApproved = inboundApproved)
                } else { Text(UNSUPPORTED_PREVIEW_COPY) }
                error?.let { WriteError(it) }
                TextButton(enabled = !busy && (inboundApproved || isFileServable(doc.scan_status, doc.file_available)), onClick = {
                    busy = true
                    scope.launch {
                        try {
                            documentsOwnedRequest(onReadFailure) {
                                openDownloaded(context, doc.id, doc.filename, if (load != null) null else doc.content_type) {
                                    load?.invoke() ?: repo.api.documentContent(familyId, doc.id)
                                }
                            }
                        } catch (cancelled: CancellationException) { throw cancelled
                        } catch (failure: Exception) { error = readFailureMessage(failure, "Couldn't save this file. Try again.")
                        } finally { busy = false }
                    }
                }) { Text("Save or share original") }
                TextButton(onClick = onDismiss) { Text("Close") }
            }
        }
    }
}
