package com.dossiermd.ui

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Matrix
import android.graphics.RectF
import android.graphics.pdf.PdfRenderer
import android.os.ParcelFileDescriptor
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxSize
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
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.CloudOff
import androidx.compose.material3.CircularProgressIndicator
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
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.Color as ComposeColor
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.window.Dialog
import androidx.exifinterface.media.ExifInterface
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.theme.ControlShape
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.IOException
import java.io.InputStream
import kotlin.math.roundToInt
import kotlin.math.sqrt

internal data class RenderedDocumentPage(val bitmap: Bitmap, val pageCount: Int)

// Rendering is replaceable in host tests; production always uses the native bounded renderer.
internal val LocalDocumentPageRenderer = staticCompositionLocalOf<(File, Int, Boolean) -> RenderedDocumentPage> { ::renderDocumentPage }

/** The most pixels an image may declare before the preview refuses it. A small, highly
 *  compressible PNG can declare 40,000 × 40,000. Twin: iOS `UI/ImagePreview.swift`. */
internal const val DOCUMENT_PREVIEW_PIXEL_BUDGET = 100_000_000L

/** The most pixels an image is decoded to for the card, and a page or image for a zoomed view.
 *  At four bytes each that is 16 MB and 64 MB. An image is only ever halved, so the detail cap is
 *  four times the card's: any image the card shows reduced gets sharper when zoomed. */
internal const val PREVIEW_IMAGE_PIXELS = 4_000_000L
internal const val PREVIEW_DETAIL_PIXELS = 4 * PREVIEW_IMAGE_PIXELS

/** The file cannot be shown at all, so the preview says so instead of offering a retry. */
internal class UnsupportedPreviewException : Exception(UNSUPPORTED_PREVIEW_COPY)

/** What [DocumentPreview] can draw; every other kind has its own viewer or none. */
internal fun hasDocumentPreview(doc: DocumentOut): Boolean =
    fileMetadata(doc.filename, doc.content_type).previewKind in listOf("pdf", "image")

/** One bounded page bitmap; [detail] renders it large enough to stay sharp when zoomed. The
 *  renderer and descriptor close on every path. */
internal fun renderDocumentPage(file: File, pageIndex: Int, detail: Boolean = false): RenderedDocumentPage =
    ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY).use { descriptor ->
        PdfRenderer(descriptor).use { renderer ->
            renderer.openPage(pageIndex.coerceIn(0, renderer.pageCount - 1)).use { page ->
                val scale = if (detail) minOf(sqrt(PREVIEW_DETAIL_PIXELS.toFloat() / page.width / page.height), 8f)
                    else minOf(1200f / page.width, 1600f / page.height, 2f)
                val bitmap = Bitmap.createBitmap((page.width * scale).toInt().coerceAtLeast(1), (page.height * scale).toInt().coerceAtLeast(1), Bitmap.Config.ARGB_8888)
                bitmap.eraseColor(Color.WHITE) // PDF paper is white, independent of app theme.
                try {
                    page.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                    RenderedDocumentPage(bitmap, renderer.pageCount)
                } catch (error: Throwable) { bitmap.recycle(); throw error }
            }
        }
    }

/** One image document as a single upright page. The size is read from the header first: an image over
 *  [DOCUMENT_PREVIEW_PIXEL_BUDGET] is refused before any pixel is decoded, and the rest is decoded
 *  downsampled to a pixel cap. */
internal fun renderDocumentImage(file: File, detail: Boolean = false): RenderedDocumentPage {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeFile(file.path, bounds)
    val width = bounds.outWidth.toLong()
    val height = bounds.outHeight.toLong()
    if (width <= 0 || height <= 0) throw IOException("Unreadable image")
    if (width * height > DOCUMENT_PREVIEW_PIXEL_BUDGET) throw UnsupportedPreviewException()
    val cap = if (detail) PREVIEW_DETAIL_PIXELS else PREVIEW_IMAGE_PIXELS
    var sample = 1
    while ((width / sample) * (height / sample) > cap) sample *= 2
    val decoded = BitmapFactory.decodeFile(file.path, BitmapFactory.Options().apply { inSampleSize = sample })
        ?: throw IOException("Unreadable image")
    // A phone stores a portrait photo sideways and records the turn in EXIF, which BitmapFactory ignores.
    val turn = Matrix().apply {
        val exif = try { ExifInterface(file) } catch (_: IOException) { return@apply }
        if (exif.isFlipped) postScale(-1f, 1f)
        postRotate(exif.rotationDegrees.toFloat())
    }
    if (turn.isIdentity && !decoded.hasAlpha() && decoded.config == Bitmap.Config.ARGB_8888) return RenderedDocumentPage(decoded, 1)
    // Redrawn on white, like a PDF page: dark text on a transparent image would vanish on a dark
    // screen, and a 16-bit image decodes to eight bytes a pixel, which can be too large to draw.
    val frame = RectF(0f, 0f, decoded.width.toFloat(), decoded.height.toFloat()).also { turn.mapRect(it) }
    val page = Bitmap.createBitmap(frame.width().roundToInt(), frame.height().roundToInt(), Bitmap.Config.ARGB_8888)
    page.eraseColor(Color.WHITE)
    Canvas(page).apply { translate(-frame.left, -frame.top); drawBitmap(decoded, turn, null) }
    decoded.recycle()
    return RenderedDocumentPage(page, 1)
}

/** Closing cannot race a late response into recreating the removed private file. */
internal class DocumentPreviewFile(directory: File) : AutoCloseable {
    val file: File = File.createTempFile("preview-", null, directory)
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
} catch (error: OutOfMemoryError) {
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
        // Offline, an unread PDF takes the whole document page ([onOfflineUnavailable]). An image keeps
        // its notice in the card, so the page's own records and details stay readable.
        val isImage = fileMetadata(doc.filename, doc.content_type).previewKind == "image"
        ScopedDocumentPreview(repo, familyId, doc, if (isImage) 0.dp else offlineMinHeight,
            if (isImage) ({ _ -> }) else onOfflineUnavailable, onReadFailure, autoLoad, load, inboundApproved)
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
    if (!hasDocumentPreview(doc)) return
    val kind = fileMetadata(doc.filename, doc.content_type).previewKind
    val isImage = kind == "image"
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
    // Turning the phone recreates the activity. The private file is dropped and read again, but the
    // person stays on the same page, full screen if they were.
    var requested by rememberSaveable(familyId, doc.id) { mutableStateOf(autoLoad) }
    var retry by remember(familyId, doc.id) { mutableStateOf(0) }
    var page by rememberSaveable(familyId, doc.id) { mutableStateOf(0) }
    var knownPageCount by remember(familyId, doc.id) { mutableStateOf<Int?>(null) }
    // Unique private cache file per preview session; never share a mutable file across families.
    // A REGISTERED directory, not the cache root: `LocalPhi.clearAll` sweeps registered
    // directories, and a process death mid-preview otherwise orphans decrypted bytes where no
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
        if (value?.exceptionOrNull() is UnsupportedPreviewException) return@produceState
        value = null
        if (requested && (!offline || manualAttempt > handledManualAttempt)) {
            handledManualAttempt = manualAttempt
            downloading = true
            try {
                // The whole file, so the long-request cap rather than the screen-read one. The
                // chunked `cache.write` already stops at a cancellation; this is what cancels it
                // on a link that trickles bytes forever and never trips the socket timer.
                val outcome = boundedDocumentRead {
                    withContext(Dispatchers.IO) {
                        (load?.invoke() ?: documentBody(repo, familyId, doc)).use { body ->
                            body.byteStream().use { cache.write(it) }
                            val head = cache.file.inputStream().use(::readFileSignature)
                            val storedType = if (load != null) body.contentType()?.let { "${it.type}/${it.subtype}" } ?: "application/octet-stream" else doc.content_type
                            // The server found no known type in this file, so a retry cannot help.
                            if (storedType == "application/octet-stream") throw UnsupportedPreviewException()
                            val stored = classifyStoredFile(doc.filename, storedType, head).previewKind
                            check(stored == kind) { UNSUPPORTED_PREVIEW_COPY }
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
    val renderPage: suspend (Int, Boolean) -> Result<RenderedDocumentPage> = { index, detail ->
        previewResult {
            withContext(Dispatchers.IO) {
                if (isImage) renderDocumentImage(cache.file, detail) else pageRenderer(cache.file, index, detail)
            }
        }
    }
    var renderedSuccessfully by remember { mutableStateOf(false) }
    val rendered by produceState<Result<RenderedDocumentPage>?>(null, download, page) {
        value = null
        if (download?.isSuccess == true) {
            value = renderPage(page, false)
            value?.getOrNull()?.let { result ->
                renderedSuccessfully = true
                knownPageCount = result.pageCount
            }
        }
    }
    var fullScreen by rememberSaveable(familyId, doc.id) { mutableStateOf(false) }
    val pageName = if (isImage) doc.displayName else "Document page ${page + 1}"
    val unsupported = (download?.exceptionOrNull() ?: rendered?.exceptionOrNull()) is UnsupportedPreviewException
    val unavailableOffline = offline && !renderedSuccessfully && !unsupported &&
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
            !requested -> Button(onClick = { requested = true }, modifier = Modifier.fillMaxWidth()) { Text(if (isImage) "Load image preview" else "Load PDF preview") }
            unsupported -> MutedText(UNSUPPORTED_PREVIEW_COPY)
            download?.isFailure == true || rendered?.isFailure == true -> {
                MutedText("Preview unavailable. Try again, or try opening the original document below.")
                if (offline) MutedText("Connect to load the preview again.")
                TextButton(onClick = { retry++ }, enabled = !offline) { Text("Retry preview") }
            }
            rendered?.getOrNull() != null -> {
                val result = rendered!!.getOrThrow()
                Image(result.bitmap.asImageBitmap(), contentDescription = pageName,
                    modifier = Modifier.fillMaxWidth()
                        .then(if (isImage) Modifier.heightIn(max = 420.dp) else Modifier)
                        .clickable(onClickLabel = "View full screen") { fullScreen = true })
                TextButton(onClick = { fullScreen = true }) { Text("View full screen") }
                if (!isImage) MutedText("Page ${page + 1} of ${result.pageCount}")
                if (!isImage) Row {
                    TextButton(onClick = { page-- }, enabled = page > 0) { Text("Previous page") }
                    TextButton(onClick = { page++ }, enabled = page + 1 < result.pageCount) { Text("Next page") }
                }
            }
            else -> MutedText(if (isImage) "Loading image preview…" else "Loading PDF preview…")
        }
     }
    if (!unavailableOffline && !isImage) {
        knownPageCount?.let { count ->
            PdfPageSelector(count, page, onSelect = { page = it })
        }
    }
    if (unavailableOffline && offlineMinHeight > 0.dp) previewContent()
    else SectionCard("Preview") { previewContent() }
    if (fullScreen) DocumentFullScreen(
        title = doc.displayName,
        pageName = pageName,
        base = rendered?.getOrNull()?.bitmap,
        failed = unavailableOffline || download?.isFailure == true || rendered?.isFailure == true,
        page = page,
        pageCount = knownPageCount ?: 1,
        onPage = { page = it },
        renderDetail = { renderPage(page, true).getOrNull()?.bitmap },
        onDismiss = { fullScreen = false },
    )
}

/** The loaded page on the shared zoomable surface. It only paints: no link, share or external open. */
@Composable
private fun DocumentFullScreen(
    title: String,
    pageName: String,
    base: Bitmap?,
    failed: Boolean,
    page: Int,
    pageCount: Int,
    onPage: (Int) -> Unit,
    renderDetail: suspend () -> Bitmap?,
    onDismiss: () -> Unit,
) {
    val zoom = remember { ZoomState() }
    // The sharper render of exactly this page, made once, the first time it is zoomed.
    val detail by produceState<Pair<Bitmap, Bitmap>?>(null, base) {
        value = null
        if (base == null) return@produceState
        snapshotFlow { zoom.scale > 1f }.first { it }
        value = renderDetail()?.let { base to it }
    }
    Dialog(onDismissRequest = onDismiss, properties = fullScreenDialog()) {
        ViewerScaffold(title = title, subtitle = if (pageCount > 1) "Page ${page + 1} of $pageCount" else null, onDismiss = onDismiss) {
            Column(Modifier.fillMaxSize()) {
                Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                    when {
                        base != null -> ZoomableImage(
                            remember(base) { base.asImageBitmap() }, pageName, onDismiss, zoom,
                            detail = detail?.takeIf { it.first === base }?.second?.let { remember(it) { it.asImageBitmap() } },
                        )
                        failed -> Text("Preview unavailable.", color = ComposeColor.White)
                        else -> CircularProgressIndicator(color = ComposeColor.White)
                    }
                }
                Text(ZOOM_GESTURE_HINT, color = ComposeColor.White.copy(alpha = 0.7f), style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.padding(horizontal = 16.dp))
                FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Center) {
                    if (pageCount > 1) {
                        ViewerIconButton(Icons.AutoMirrored.Outlined.KeyboardArrowLeft, "Previous page", page > 0) { zoom.reset(); onPage(page - 1) }
                        ViewerIconButton(Icons.AutoMirrored.Outlined.KeyboardArrowRight, "Next page", page + 1 < pageCount) { zoom.reset(); onPage(page + 1) }
                    }
                    ZoomControls(zoom)
                }
            }
        }
    }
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
