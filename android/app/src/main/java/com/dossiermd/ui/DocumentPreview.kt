package com.dossiermd.ui

import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.pdf.PdfRenderer
import android.os.ParcelFileDescriptor
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.ui.unit.Dp
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.CloudOff
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.key
import androidx.compose.ui.Alignment
import androidx.compose.ui.unit.dp
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.theme.ControlShape
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.InputStream

internal data class RenderedDocumentPage(val bitmap: Bitmap, val pageCount: Int)

// Rendering is replaceable in host tests; production always uses the native bounded renderer.
internal val LocalDocumentPageRenderer = staticCompositionLocalOf<(File, Int) -> RenderedDocumentPage> { ::renderDocumentPage }

/** Only one bounded page bitmap is retained. The renderer and descriptor close on every path. */
internal fun renderDocumentPage(file: File, pageIndex: Int): RenderedDocumentPage =
    ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY).use { descriptor ->
        PdfRenderer(descriptor).use { renderer ->
            renderer.openPage(pageIndex.coerceIn(0, renderer.pageCount - 1)).use { page ->
                val scale = minOf(1200f / page.width, 1600f / page.height, 2f)
                val bitmap = Bitmap.createBitmap((page.width * scale).toInt().coerceAtLeast(1), (page.height * scale).toInt().coerceAtLeast(1), Bitmap.Config.ARGB_8888)
                bitmap.eraseColor(Color.WHITE) // PDF paper is white, independent of app theme.
                try {
                    page.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                    RenderedDocumentPage(bitmap, renderer.pageCount)
                } catch (error: Throwable) { bitmap.recycle(); throw error }
            }
        }
    }

/** Closing cannot race a late response into recreating the removed private file. */
internal class DocumentPreviewFile(directory: File) : AutoCloseable {
    val file: File = File.createTempFile("preview-", ".pdf", directory)
    private var closed = false
    suspend fun write(input: InputStream) {
        val output = synchronized(this) {
            if (closed) throw CancellationException("Preview closed")
            file.outputStream()
        }
        output.use {
            val buffer = ByteArray(DEFAULT_BUFFER_SIZE)
            while (true) {
                currentCoroutineContext().ensureActive()
                val count = input.read(buffer)
                if (count < 0) break
                it.write(buffer, 0, count)
            }
        }
    }
    override fun close() = synchronized(this) { closed = true; file.delete(); Unit }
}

private suspend fun <T> previewResult(block: suspend () -> T): Result<T> = try {
    Result.success(block())
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    Result.failure(error)
}

@Composable
internal fun DocumentPreview(repo: DossierMDRepository, accountId: String, familyId: String, doc: DocumentOut,
    offlineMinHeight: Dp = 0.dp,
    onOfflineUnavailable: (Boolean) -> Unit = {},
    onReadFailure: (Throwable) -> Unit = {},
    autoLoad: Boolean = false,
    load: (suspend () -> okhttp3.ResponseBody)? = null,
    /** An Inbox attachment ([DocumentOpenDialog]'s `inboundApproved`): approved by the Inbox's own
     *  policy, so its verdict-less placeholder [doc] is not a removed file. */
    inboundApproved: Boolean = false,
) {
    // A new identity must never render a prior file's remembered download/page result.
    key(repo, accountId, familyId, doc.id) {
        ScopedDocumentPreview(repo, familyId, doc, offlineMinHeight, onOfflineUnavailable, onReadFailure, autoLoad, load, inboundApproved)
    }
}

@Composable
private fun ScopedDocumentPreview(repo: DossierMDRepository, familyId: String, doc: DocumentOut,
    offlineMinHeight: Dp,
    onOfflineUnavailable: (Boolean) -> Unit,
    onReadFailure: (Throwable) -> Unit,
    autoLoad: Boolean,
    load: (suspend () -> okhttp3.ResponseBody)?,
    inboundApproved: Boolean,
) {
    if (fileMetadata(doc.filename, doc.content_type).previewKind != "pdf") return
    // Background malware scan: no preview request until the file has been checked (it would 409),
    // except the uploader's own copy; a removed file has nothing to preview. Only a stored
    // document is gated: a supplied `load` serves under its own policy. Twin: iOS
    // DocumentPreviewCard (`load == nil` + `inboundApproved`) ↔ web DocumentPreview (`gated`).
    val gate = if (inboundApproved) ScanGate.OPEN else scanGateFor(doc)
    if (load == null && (gate == ScanGate.CHECKING || gate == ScanGate.REMOVED)) {
        SectionCard("Preview") { MutedText(scanGateHint(gate, doc.file_available).orEmpty()) }
        return
    }
    val context = LocalContext.current
    var requested by remember(familyId, doc.id) { mutableStateOf(autoLoad) }
    var retry by remember(familyId, doc.id) { mutableStateOf(0) }
    var page by remember(familyId, doc.id) { mutableStateOf(0) }
    var knownPageCount by remember(familyId, doc.id) { mutableStateOf<Int?>(null) }
    // Unique private cache file per preview session; never share a mutable file across families.
    // A REGISTERED directory, not the cache root: `LocalPhi.clearAll` sweeps registered
    // directories, and a process death mid-preview otherwise orphans decrypted PDF bytes where no
    // sweep can reach them (the `close()` below only covers an orderly dispose).
    val cache = remember(familyId, doc.id) {
        DocumentPreviewFile(LocalPhi.cacheDir(context, LocalPhi.PREVIEWS_DIR))
    }
    DisposableEffect(cache) { onDispose { cache.close() } }
    val offline = OfflineState.offline
    var completedRetry by remember { mutableStateOf(-1) }
    var manualAttempt by remember { mutableStateOf(0) }
    var handledManualAttempt by remember { mutableStateOf(0) }
    var downloading by remember { mutableStateOf(false) }
    val download by produceState<Result<Unit>?>(null, requested, retry, offline, manualAttempt) {
        // A completed private preview remains usable when connectivity drops. Waiting below
        // is foreground-only: closing/changing this preview cancels it and removes the file.
        if (value?.isSuccess == true && completedRetry == retry) return@produceState
        value = null
        if (requested && (!offline || manualAttempt > handledManualAttempt)) {
            handledManualAttempt = manualAttempt
            downloading = true
            try {
                // The whole PDF, so the long-request cap rather than the screen-read one. The
                // chunked `cache.write` already stops at a cancellation; this is what cancels it
                // on a link that trickles bytes forever and never trips the socket timer.
                val outcome = boundedDocumentRead {
                    withContext(Dispatchers.IO) {
                        (load?.invoke() ?: documentBody(repo, familyId, doc)).use { body ->
                            body.byteStream().use { cache.write(it) }
                            val head = cache.file.inputStream().use(::readFileSignature)
                            check(classifyStoredFile(doc.filename, if (load != null) body.contentType()?.let { "${it.type}/${it.subtype}" } ?: "application/octet-stream" else doc.content_type, head).previewKind == "pdf") { UNSUPPORTED_PREVIEW_COPY }
                        }
                    }
                }
                currentCoroutineContext().ensureActive()
                value = outcome
                outcome.exceptionOrNull()?.let(onReadFailure)
                if (outcome.isSuccess) {
                    completedRetry = retry
                    // Automatic evidence, so the damped exit: `markOnline` is for an authoritative
                    // return (sign-in, unlock, wipe) and forgets the flap history. A "Try now"
                    // below armed the retry, which lets this end the episode at once.
                    OfflineState.markReachable()
                }
            } finally { downloading = false }
        }
    }
    val pageRenderer = LocalDocumentPageRenderer.current
    var renderedSuccessfully by remember { mutableStateOf(false) }
    val rendered by produceState<Result<RenderedDocumentPage>?>(null, download, page) {
        value = null
        if (download?.isSuccess == true) {
            value = previewResult { withContext(Dispatchers.IO) { pageRenderer(cache.file, page) } }
            value?.getOrNull()?.let { result ->
                renderedSuccessfully = true
                knownPageCount = result.pageCount
            }
        }
    }
    val unavailableOffline = offline && !renderedSuccessfully &&
        (download?.isSuccess != true || (offlineMinHeight > 0.dp && rendered?.isFailure == true))
    SideEffect { onOfflineUnavailable(unavailableOffline) }
    val previewContent: @Composable () -> Unit = {
        when {
            unavailableOffline -> Column(
                Modifier.fillMaxWidth().heightIn(min = offlineMinHeight).padding(vertical = 16.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(12.dp, Alignment.CenterVertically),
            ) {
                Icon(Icons.Outlined.CloudOff, contentDescription = null, modifier = Modifier.size(48.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant)
                Text(if (offlineMinHeight > 0.dp) "Not available on this device" else "Preview not available offline", style = MaterialTheme.typography.titleMedium, textAlign = TextAlign.Center)
                Text("The document entry is available, but this ${formatBytes(doc.size_bytes)} file has no usable preview loaded here.", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)
                if (requested) {
                    MutedText(if (downloading) "Trying to connect…" else
                        "Waiting for DossierMD to reconnect. Keep this screen open, or try loading now.")
                    if (download?.isFailure == true) MutedText("Couldn't load the preview yet.")
                    // Arms the retry first: while known-offline every call is answered "offline"
                    // inside the app (`KnownOfflineApi`) unless the user asked, so without it this
                    // button could only repeat the failure it was tapped on.
                    Button(onClick = { OfflineState.retry(); if (download?.isSuccess == true) retry++; manualAttempt++ }, enabled = !downloading) { Text("Try now") }
                    TextButton(onClick = { requested = false }) { Text("Cancel waiting") }
                } else {
                    MutedText("You can wait for a connection while keeping this screen open.")
                    Button(onClick = { if (download?.isSuccess == true) retry++; requested = true }) { Text("Load when online") }
                }
            }
            !requested -> Button(onClick = { requested = true }, modifier = Modifier.fillMaxWidth()) { Text("Load PDF preview") }
            download?.isFailure == true || rendered?.isFailure == true -> {
                MutedText("Preview unavailable. Try again, or try opening the original document below.")
                if (offline) MutedText("Connect to load the preview again.")
                TextButton(onClick = { retry++ }, enabled = !offline) { Text("Retry preview") }
            }
            rendered?.getOrNull() != null -> {
                val result = rendered!!.getOrThrow()
                Image(result.bitmap.asImageBitmap(), contentDescription = "Document page ${page + 1}", modifier = Modifier.fillMaxWidth())
                MutedText("Page ${page + 1} of ${result.pageCount}")
                Row {
                    TextButton(onClick = { page-- }, enabled = page > 0) { Text("Previous page") }
                    TextButton(onClick = { page++ }, enabled = page + 1 < result.pageCount) { Text("Next page") }
                }
            }
            else -> MutedText("Loading PDF preview…")
        }
     }
    if (!unavailableOffline) {
        knownPageCount?.let { count ->
            PdfPageSelector(count, page, onSelect = { page = it })
        }
    }
    if (unavailableOffline && offlineMinHeight > 0.dp) previewContent()
    else SectionCard("Preview") { previewContent() }
}

/** The most page tiles the selector offers. The count is what the PDF CLAIMS (`/Count`), not what
 *  it holds, so a one-page file can declare a million; pages past this are reached with the
 *  preview's Previous/Next page buttons. */
internal const val PDF_PAGE_TILES_MAX = 500

/** Renderer-backed page navigation; no tile is shown until the authentic PDF count is known.
 *  Lazy and capped at [PDF_PAGE_TILES_MAX]: only the tiles on screen are composed. */
@Composable
internal fun PdfPageSelector(
    pageCount: Int,
    selectedPage: Int,
    onSelect: (Int) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (pageCount <= 0) return
    LazyRow(
        modifier.fillMaxWidth().selectableGroup(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        items(minOf(pageCount, PDF_PAGE_TILES_MAX)) { index ->
            val selected = index == selectedPage
            Box(
                Modifier
                    .width(88.dp)
                    .height(52.dp)
                    .clip(ControlShape)
                    .background(MaterialTheme.colorScheme.surfaceVariant)
                    .border(
                        width = if (selected) 2.dp else 1.dp,
                        color = if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant,
                        shape = ControlShape,
                    )
                    .selectable(selected = selected, role = Role.Tab, onClick = { onSelect(index) })
                    .semantics { contentDescription = "Page ${index + 1} of $pageCount" },
                contentAlignment = Alignment.BottomCenter,
            ) {
                Text(
                    "${index + 1}",
                    modifier = Modifier.padding(bottom = 4.dp),
                    style = MaterialTheme.typography.labelSmall,
                    color = if (selected) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}
