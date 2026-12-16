package com.dossiermd.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateCentroidSize
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.PointerInputScope
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlin.math.abs
import kotlin.math.roundToInt

/** Whether a document is a DICOM image we should open with the in-app viewer
 *  (rather than the system download/intent). Mirrors the web's content-type check. */
fun DocumentOut.isDicom(): Boolean {
    val ct = content_type.lowercase()
    val name = filename.lowercase()
    return ct == "application/dicom" || ct == "image/dicom" ||
        name.endsWith(".dcm") || name.endsWith(".dicom")
}

/**
 * Full-screen, zoomable single-slice DICOM viewer — the Android mirror of opening one
 * DICOM in-app (the web app renders it inline via `lib/dicom.ts`). It downloads the
 * decrypted bytes through the authenticated content endpoint, decodes off the main
 * thread with [DicomDecoder], and shows a pinch-to-zoom / drag-to-pan image. If decode
 * returns null (a compressed transfer syntax we can't handle), it calls [onUnsupported]
 * so the caller falls back to the system download path.
 */
@Composable
fun DicomViewer(
    repo: DossierMDRepository,
    familyId: String,
    doc: DocumentOut,
    onDismiss: () -> Unit,
    onUnsupported: () -> Unit,
    personName: String? = null,
    fallbackError: String? = null,
    onReadFailure: (Throwable) -> Unit = {},
) = androidx.compose.runtime.key(repo, familyId, doc.id) {
    var image by remember { mutableStateOf<ImageBitmap?>(null) }
    var state by remember { mutableStateOf<SliceState>(SliceState.Loading) }

    var retry by remember { mutableStateOf(0) }
    LaunchedEffect(doc.id, retry) {
        state = SliceState.Loading
        try {
            // A whole DICOM file, so bounded like one ([boundedDocumentRead]). Unbounded, a link
            // trickling bytes held this spinner for as long as it lasted.
            val bytes = boundedDocumentRead {
                documentsOwnedRequest(onReadFailure) { documentBytes(repo, familyId, doc) }
            }.getOrThrow()
            val bmp = if (classifyStoredFile(doc.filename, doc.content_type, bytes.copyOfRange(0, minOf(bytes.size, FILE_SIGNATURE_BYTES))).previewKind == "dicom") withContext(Dispatchers.Default) { DicomDecoder.decode(bytes) } else null
            image = bmp?.asImageBitmap()
            state = if (bmp == null) SliceState.Unsupported else SliceState.Ready
        } catch (cancelled: CancellationException) { throw cancelled }
        catch (_: Exception) { state = SliceState.Failed }

    }

    Dialog(onDismissRequest = onDismiss, properties = fullScreenDialog()) {
        ViewerScaffold(title = doc.displayName, subtitle = personName, onDismiss = onDismiss) {
            Column(Modifier.fillMaxSize()) {
                fallbackError?.let { Text(it, color = Color.White, modifier = Modifier.padding(16.dp)) }
                Box(Modifier.weight(1f).fillMaxWidth()) {
                    when (state) {
                        SliceState.Loading -> Loading()
                        SliceState.Unsupported -> Unsupported(onDownload = if (isFileServable(doc.scan_status, doc.file_available)) onUnsupported else null)
                        SliceState.Failed -> FetchFailed { retry++ }
                        SliceState.Ready -> image?.let { ZoomableImage(it, doc.displayName, onDismiss) }
                    }
                }
            }
        }
    }
}

/**
 * Full-screen, scrollable DICOM **series** viewer for a collection — the Android mirror
 * of `web/src/components/DicomSeriesViewer.tsx`. Moves through a collection's slices
 * with a slider / arrows; each slice decodes on demand (and the chosen slice is cached).
 * Non-image sidecars (DICOMDIR/readme) are filtered out via [DicomDecoder.isViewableSlice];
 * a slice whose transfer syntax we can't decode shows a per-slice download fallback.
 */
@Composable
fun DicomSeriesViewer(
    repo: DossierMDRepository,
    familyId: String,
    name: String,
    slices: List<DocumentOut>,
    onDismiss: () -> Unit,
    onDownload: (DocumentOut) -> Unit,
    personName: String? = null,
    downloadError: String? = null,
    onReadFailure: (Throwable) -> Unit = {},
) = androidx.compose.runtime.key(repo, familyId, slices.map { it.id }) {
    // Only real image slices (drop DICOMDIR/readme/etc.).
    val docs = remember(slices) { slices.filter { it.isDicom() && DicomDecoder.isViewableSlice(it.filename) } }
    var index by remember { mutableStateOf(0) }
    // doc id -> decoded image (null entry = decoded-but-unsupported). Missing = not loaded.
    val cache = remember { androidx.compose.runtime.mutableStateMapOf<String, ImageBitmap?>() }
    var state by remember { mutableStateOf<SliceState>(SliceState.Loading) }

    val current = docs.getOrNull(index)

    var retry by remember { mutableStateOf(0) }
    LaunchedEffect(current?.id, retry) {
        val doc = current ?: return@LaunchedEffect
        // Evict decoded slices outside a small window around the current one (current ± 2), so
        // scrolling a long series doesn't retain every bitmap forever. Matches the web viewer.
        val keepIds = ((index - 2)..(index + 2)).mapNotNull { docs.getOrNull(it)?.id }.toSet()
        cache.keys.toList().forEach { if (it !in keepIds) cache.remove(it) }
        if (cache.containsKey(doc.id)) {
            state = if (cache[doc.id] != null) SliceState.Ready else SliceState.Unsupported
            return@LaunchedEffect
        }
        state = SliceState.Loading
        try {
            // A slice is a whole file, and a CR/DX slice a whole radiograph: bounded like any
            // document ([boundedDocumentRead]). The screen-read cap made a slice that needs longer
            // on this link one that could never load. Moving to another slice or closing the
            // viewer still cancels the read at its next chunk.
            val bytes = boundedDocumentRead {
                documentsOwnedRequest(onReadFailure) { documentBytes(repo, familyId, doc) }
            }.getOrThrow()
            val bmp = if (classifyStoredFile(doc.filename, doc.content_type, bytes.copyOfRange(0, minOf(bytes.size, FILE_SIGNATURE_BYTES))).previewKind == "dicom") withContext(Dispatchers.Default) { DicomDecoder.decode(bytes) } else null
            cache[doc.id] = bmp?.asImageBitmap()
            state = if (bmp == null) SliceState.Unsupported else SliceState.Ready
        } catch (cancelled: CancellationException) { throw cancelled }
        catch (_: Exception) { state = SliceState.Failed }

    }

    Dialog(onDismissRequest = onDismiss, properties = fullScreenDialog()) {
        ViewerScaffold(
            // The person folds into the title line and the slice position becomes the subtitle
            // ("n / m"), matching frames 33/34's two-line header instead of three stacked lines.
            title = if (personName != null) "$name — $personName" else name,
            subtitle = if (docs.isNotEmpty()) "${index + 1} / ${docs.size}" else null,
            onDismiss = onDismiss,
        ) {
            if (docs.isEmpty()) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text("This collection has no viewable images.", color = Color.White)
                }
                return@ViewerScaffold
            }
            Column(Modifier.fillMaxSize()) {
                downloadError?.let { Text(it, color = Color.White, modifier = Modifier.padding(16.dp)) }
                Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                    when (state) {
                        SliceState.Loading -> Loading()
                        SliceState.Failed -> FetchFailed { retry++ }
                        SliceState.Ready -> cache[current?.id]?.let { ZoomableImage(it, current?.displayName ?: "", onDismiss) }
                        SliceState.Unsupported -> Unsupported(
                            onDownload = current?.takeIf { isFileServable(it.scan_status, it.file_available) }?.let { d -> { onDownload(d) } },
                        )
                    }
                }
                if (current != null) {
                    Text(
                        current.displayName,
                        color = Color.White.copy(alpha = 0.7f),
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                        maxLines = Int.MAX_VALUE,
                    )
                }
                Text("Pinch to zoom · drag to pan · double-tap to fit width · at 1×, swipe down to close" + if (slices.size > docs.size) " · ${slices.size - docs.size} ${if (slices.size - docs.size == 1) "file" else "files"} omitted" else "",
                    color = Color.White.copy(alpha = 0.7f), style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.padding(horizontal = 16.dp))
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    IconButton(onClick = { if (index > 0) index-- }, enabled = index > 0) {
                        Icon(
                            Icons.AutoMirrored.Outlined.KeyboardArrowLeft,
                            contentDescription = "Previous slice",
                            tint = Color.White,
                        )
                    }
                    Slider(
                        enabled = docs.size > 1,
                        value = index.toFloat(),
                        onValueChange = { index = it.toInt().coerceIn(0, docs.size - 1) },
                        valueRange = 0f..(docs.size - 1).coerceAtLeast(1).toFloat(),
                        steps = (docs.size - 2).coerceAtLeast(0),
                        // The plain Material3 default (thin light track) read as a stock progress
                        // bar rather than a scrubber against the black viewer.
                        colors = SliderDefaults.colors(
                            thumbColor = MaterialTheme.colorScheme.primary,
                            activeTrackColor = MaterialTheme.colorScheme.primary,
                            inactiveTrackColor = Color.White.copy(alpha = 0.3f),
                        ),
                        modifier = Modifier.weight(1f),
                    )
                    IconButton(
                        onClick = { if (index < docs.size - 1) index++ },
                        enabled = index < docs.size - 1,
                    ) {
                        Icon(
                            Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                            contentDescription = "Next slice",
                            tint = Color.White,
                        )
                    }
                }
            }
        }
    }
}

private enum class SliceState { Loading, Ready, Unsupported, Failed }

private fun fullScreenDialog() = DialogProperties(usePlatformDefaultWidth = false)

/** Black full-bleed canvas with a top bar (title + close), shared by both viewers. */
@Composable
private fun ViewerScaffold(
    title: String,
    subtitle: String? = null,
    onDismiss: () -> Unit,
    content: @Composable () -> Unit,
) {
    Box(Modifier.fillMaxSize().background(Color.Black)) {
        Column(Modifier.fillMaxSize()) {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f).padding(start = 8.dp)) {
                    Text(
                        title,
                        color = Color.White,
                        style = MaterialTheme.typography.titleMedium,
                        maxLines = Int.MAX_VALUE,
                    )
                    if (subtitle != null) {
                        Text(
                            subtitle,
                            color = Color.White.copy(alpha = 0.7f),
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Outlined.Close, contentDescription = "Close", tint = Color.White)
                }
            }
            Box(Modifier.weight(1f).fillMaxWidth()) { content() }
        }
    }
}

@Composable
private fun Loading() {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        CircularProgressIndicator(color = Color.White, modifier = Modifier.size(28.dp))
    }
}

@Composable
private fun FetchFailed(onRetry: () -> Unit) {
    Column(Modifier.fillMaxSize().padding(24.dp), verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally) {
        Text("Couldn't load this slice.", color = Color.White)
        TextButton(onClick = onRetry) { Text("Retry", color = Color.White) }
    }
}

@Composable
private fun Unsupported(onDownload: (() -> Unit)? = null) {
    Column(
        Modifier.fillMaxSize().padding(24.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(
            UNSUPPORTED_PREVIEW_COPY,
            color = Color.White,
            style = MaterialTheme.typography.bodyLarge,
        )
        Text(
            "This file uses an unsupported format or has no decodable image — download it to view.",
            color = Color.White.copy(alpha = 0.7f),
            style = MaterialTheme.typography.bodySmall,
        )
        if (onDownload != null) {
            TextButton(onClick = onDownload, modifier = Modifier.padding(top = 12.dp)) {
                Icon(Icons.Outlined.Download, contentDescription = null, tint = Color.White)
                Text("  Download slice", color = Color.White)
            }
        }
    }
}

private const val DICOM_MAX_SCALE = 6f
private const val DICOM_BASE_SCALE_EPSILON = 0.001f
private const val DICOM_DISMISS_DISTANCE_DP = 96f
private const val DICOM_VERTICAL_DOMINANCE = 1.25f

private fun dicomFitWidthScale(viewport: IntSize, bitmap: ImageBitmap): Float {
    if (
        viewport.width <= 0 ||
        viewport.height <= 0 ||
        bitmap.width <= 0 ||
        bitmap.height <= 0
    ) {
        return 1f
    }
    val widthScale = viewport.width.toFloat() * bitmap.height /
        (viewport.height.toFloat() * bitmap.width)
    return widthScale.coerceIn(1f, DICOM_MAX_SCALE)
}

internal fun shouldDismissDicomSwipe(
    startScale: Float,
    pan: Offset,
    thresholdPx: Float,
    pointerCount: Int,
): Boolean =
    pointerCount == 1 &&
        abs(startScale - 1f) <= DICOM_BASE_SCALE_EPSILON &&
        pan.y >= thresholdPx &&
        pan.y > abs(pan.x) * DICOM_VERTICAL_DOMINANCE

/**
 * The existing transform detector with one extra piece of lifecycle: the complete one-finger
 * displacement is available after pointer-up, so a base-scale downward swipe can dismiss once.
 */
private suspend fun PointerInputScope.detectDicomTransformGestures(
    scaleAtStart: () -> Float,
    onTransform: (pan: Offset, zoom: Float) -> Unit,
    onDismiss: () -> Unit,
) {
    awaitEachGesture {
        var cumulativeZoom = 1f
        var cumulativePan = Offset.Zero
        var pastTouchSlop = false
        var pointerCount = 1
        var canceled = false
        val touchSlop = viewConfiguration.touchSlop

        awaitFirstDown(requireUnconsumed = false)
        val startScale = scaleAtStart()
        do {
            val event = awaitPointerEvent()
            // detectTapGestures consumes tap-up, but never a pressed drag event. Ignore that
            // release-only consumption so the double-tap detector can share this canvas.
            canceled = event.changes.any { it.isConsumed && it.pressed }
            if (!canceled) {
                pointerCount = maxOf(
                    pointerCount,
                    event.changes.count { it.pressed || it.previousPressed },
                )
                val zoomChange = event.calculateZoom()
                val panChange = event.calculatePan()
                cumulativeZoom *= zoomChange
                cumulativePan += panChange

                if (!pastTouchSlop) {
                    val centroidSize = event.calculateCentroidSize(useCurrent = false)
                    val zoomMotion = abs(1f - cumulativeZoom) * centroidSize
                    if (zoomMotion > touchSlop || cumulativePan.getDistance() > touchSlop) {
                        pastTouchSlop = true
                    }
                }

                if (pastTouchSlop) {
                    if (zoomChange != 1f || panChange != Offset.Zero) {
                        onTransform(panChange, zoomChange)
                    }
                    event.changes.forEach { change ->
                        if (change.positionChanged()) change.consume()
                    }
                }
            }
        } while (!canceled && event.changes.any { it.pressed })

        if (
            !canceled &&
            pastTouchSlop &&
            shouldDismissDicomSwipe(
                startScale,
                cumulativePan,
                DICOM_DISMISS_DISTANCE_DP.dp.toPx(),
                pointerCount,
            )
        ) {
            onDismiss()
        }
    }
}

/** Pinch-to-zoom, drag-to-pan, double-tap fit and base-scale swipe dismissal. */
@Composable
private fun ZoomableImage(
    bitmap: ImageBitmap,
    description: String,
    onDismiss: () -> Unit,
) {
    var scale by remember { mutableStateOf(1f) }
    var offsetX by remember { mutableStateOf(0f) }
    var offsetY by remember { mutableStateOf(0f) }
    var viewport by remember { mutableStateOf(IntSize.Zero) }
    // Reset transform when the displayed bitmap changes (scrolling the series).
    LaunchedEffect(bitmap) { scale = 1f; offsetX = 0f; offsetY = 0f }
    val fitWidthScale = dicomFitWidthScale(viewport, bitmap)
    val zoomPercent = (scale * 100f).roundToInt()
    val zoomState = if (
        fitWidthScale > 1f + DICOM_BASE_SCALE_EPSILON &&
        abs(scale - fitWidthScale) <= DICOM_BASE_SCALE_EPSILON
    ) {
        "Fit to width, $zoomPercent%"
    } else {
        "Zoom $zoomPercent%"
    }
    val fitToWidth = {
        scale = fitWidthScale
        offsetX = 0f
        offsetY = 0f
    }

    Box(
        Modifier
            .fillMaxSize()
            .onSizeChanged { viewport = it }
            .pointerInput(bitmap, fitWidthScale) {
                detectTapGestures(
                    onDoubleTap = { fitToWidth() },
                )
            }
            .pointerInput(bitmap, onDismiss) {
                detectDicomTransformGestures(
                    scaleAtStart = { scale },
                    onTransform = { pan, zoom ->
                        scale = (scale * zoom).coerceIn(1f, DICOM_MAX_SCALE)
                        if (scale > 1f) {
                            offsetX += pan.x
                            offsetY += pan.y
                        } else {
                            offsetX = 0f
                            offsetY = 0f
                        }
                    },
                    onDismiss = onDismiss,
                )
            },
        contentAlignment = Alignment.Center,
    ) {
        Image(
            bitmap = bitmap,
            contentDescription = description,
            contentScale = ContentScale.Fit,
            modifier = Modifier
                .fillMaxSize()
                .semantics {
                    stateDescription = zoomState
                    onClick(label = "Fit to width") {
                        fitToWidth()
                        true
                    }
                }
                .graphicsLayer(
                    scaleX = scale,
                    scaleY = scale,
                    translationX = offsetX,
                    translationY = offsetY,
                ),
        )
    }
}
