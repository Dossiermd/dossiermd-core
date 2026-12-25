package com.dossiermd.ui

import android.content.Context
import android.content.Intent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import java.io.File
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

/** A finished download waiting in the app's cache. It goes with the session, and an app lock removes
 *  it once it is an hour old ([LocalPhi]). */
internal data class ReadyExport(val id: String, val file: File, val format: GeneratedFileFormat, val message: String)

private const val EXPORT_GONE = "This download is no longer on your phone. Download it again."

/** A line about an export, read out when it changes. */
@Composable
internal fun ExportStatus(text: String) {
    Box(Modifier.semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite }) { MutedText(text) }
}

/** What to do with a finished download. Android's share sheet often has no way to keep a file on the
 *  phone, so saving is its own button. Both stay until the next download, so a closed picker or
 *  sheet loses nothing. */
@Composable
internal fun ReadyExportActions(ready: ReadyExport, shareTitle: String) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val owner = remember(ready) { DownloadOwner() }
    DisposableEffect(owner) { onDispose { owner.invalidate() } }
    var saving by remember(ready) { mutableStateOf(false) }
    var message by remember(ready) { mutableStateOf(ready.message) }
    val prepared = remember(ready) {
        PreparedDocumentDownload(ready.file, generatedFileSafety(ready.format), ready.file.name)
    }
    val picker = rememberLauncherForActivityResult(PreparedDocumentContract(), afterUnlock { destination ->
        if (destination == null) return@afterUnlock
        saving = true
        message = "Saving…"
        scope.launch {
            message = try {
                downloadDocument(context, prepared, destination, owner)
                if (ready.format == GeneratedFileFormat.ENC) "Saved. ${DataPortabilityCopy.unlockReminder}" else "Saved."
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                if (ready.file.exists()) "Couldn't save the file. Try again." else EXPORT_GONE
            } finally {
                saving = false
            }
        }
    })
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        ExportStatus(message)
        Button(
            enabled = !saving,
            onClick = {
                when {
                    !ready.file.exists() -> message = EXPORT_GONE
                    else -> try {
                        picker.launch(prepared)
                    } catch (_: android.content.ActivityNotFoundException) {
                        message = "This phone has no app for saving files. Share it instead."
                    }
                }
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Save to this phone") }
        OutlinedButton(
            enabled = !saving,
            onClick = { if (ready.file.exists()) shareExport(context, ready, shareTitle) else message = EXPORT_GONE },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Share") }
    }
}

internal fun shareExport(context: Context, ready: ReadyExport, title: String) {
    val uri = androidx.core.content.FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", ready.file)
    val share = Intent(Intent.ACTION_SEND).apply {
        type = ready.format.mime
        putExtra(Intent.EXTRA_STREAM, uri)
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
    context.startActivity(Intent.createChooser(share, title))
}
