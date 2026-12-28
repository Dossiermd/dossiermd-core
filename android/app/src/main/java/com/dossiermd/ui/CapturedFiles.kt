package com.dossiermd.ui

import android.content.Context
import android.net.Uri
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.FileProvider
import java.io.File

/** The photos and scans a form took. They are decrypted files in the app's cache, so each one goes as soon
 *  as the form no longer needs it, and all of them when the form closes. */
internal class CapturedFiles(private val context: Context) {
    private val files = mutableMapOf<Uri, File>()

    /** Where the camera app writes the next photo. The FileProvider only exposes the cache's `docs/` and
     *  `exports/` subdirectories. */
    fun newPhoto(): Uri {
        val file = File.createTempFile(LocalPhi.PHOTO_PREFIX, ".jpg", LocalPhi.cacheDir(context, "docs"))
        return FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file).also { files[it] = file }
    }

    /** The scanner library writes its PDF to [LocalPhi.SCANS_DIR] and answers with a `file:` address. */
    fun addScan(uri: Uri) {
        if (uri.scheme == "file") uri.path?.let { files[uri] = File(it) }
    }

    fun deleteAllBut(kept: Uri?) {
        files.entries.removeAll { (uri, file) -> (uri != kept).also { if (it) file.delete() } }
    }
}

@Composable
internal fun rememberCapturedFiles(): CapturedFiles {
    val context = LocalContext.current
    val captured = remember { CapturedFiles(context) }
    DisposableEffect(captured) { onDispose { captured.deleteAllBut(null) } }
    return captured
}
