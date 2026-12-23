package com.dossiermd.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateCentroidSize
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.FitScreen
import androidx.compose.material.icons.outlined.ZoomIn
import androidx.compose.material.icons.outlined.ZoomOut
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.pointer.PointerInputScope
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import kotlin.math.abs
import kotlin.math.roundToInt

/** The one zoomable surface: scans ([DicomViewer]) and full-screen document pages and photos.
 *  Twin: iOS `UI/ZoomableImage.swift`. */
internal const val ZOOM_GESTURE_HINT = "Pinch to zoom · drag to pan · double-tap to fit width · at 1×, swipe down to close"
internal const val ZOOM_MAX_SCALE = 6f
private const val ZOOM_BUTTON_STEP = 1.5f
private const val ZOOM_SCALE_EPSILON = 0.001f
private const val ZOOM_DISMISS_DISTANCE_DP = 96f
private const val ZOOM_VERTICAL_DOMINANCE = 1.25f

/** Scale and pan of content drawn whole ([ContentScale.Fit]) in the viewport at 1×. Scale stays in
 *  1..[maxScale], and a pan stops at the content's edge, so it can never leave the screen. */
@Stable
internal class ZoomState {
    var scale by mutableStateOf(1f)
        private set
    var offset by mutableStateOf(Offset.Zero)
        private set
    private var viewport by mutableStateOf(IntSize.Zero)
    private var content by mutableStateOf(IntSize.Zero)

    /** The scale at which the content is as wide as the viewport. */
    val fitWidthScale: Float
        get() = if (viewport.width <= 0 || viewport.height <= 0 || content.width <= 0 || content.height <= 0) 1f
        else (viewport.width.toFloat() * content.height / (viewport.height.toFloat() * content.width)).coerceAtLeast(1f)

    /** A long narrow image, such as a tall screenshot, may need more than [ZOOM_MAX_SCALE] to fill the width. */
    val maxScale: Float get() = maxOf(ZOOM_MAX_SCALE, fitWidthScale)

    val isFitWidth: Boolean get() = abs(scale - fitWidthScale) <= ZOOM_SCALE_EPSILON

    fun measure(viewport: IntSize = this.viewport, content: IntSize = this.content) {
        this.viewport = viewport
        this.content = content
        scale = scale.coerceAtMost(maxScale)
        offset = clamped(offset, scale)
    }

    /** Zoom about the viewport's centre, then move by [pan]. */
    fun transform(zoom: Float, pan: Offset = Offset.Zero) {
        val next = (scale * zoom).coerceIn(1f, maxScale)
        offset = clamped(offset * (next / scale) + pan, next)
        scale = next
    }

    fun fitWidth() { scale = fitWidthScale; offset = Offset.Zero }

    fun reset() { scale = 1f; offset = Offset.Zero }

    private fun clamped(offset: Offset, scale: Float): Offset {
        if (content.width <= 0 || content.height <= 0) return Offset.Zero
        val fit = minOf(viewport.width.toFloat() / content.width, viewport.height.toFloat() / content.height)
        val maxX = ((content.width * fit * scale - viewport.width) / 2f).coerceAtLeast(0f)
        val maxY = ((content.height * fit * scale - viewport.height) / 2f).coerceAtLeast(0f)
        return Offset(offset.x.coerceIn(-maxX, maxX), offset.y.coerceIn(-maxY, maxY))
    }
}

internal fun shouldDismissZoomSwipe(
    startScale: Float,
    pan: Offset,
    thresholdPx: Float,
    pointerCount: Int,
): Boolean =
    pointerCount == 1 &&
        abs(startScale - 1f) <= ZOOM_SCALE_EPSILON &&
        pan.y >= thresholdPx &&
        pan.y > abs(pan.x) * ZOOM_VERTICAL_DOMINANCE

/**
 * The existing transform detector with one extra piece of lifecycle: the complete one-finger
 * displacement is available after pointer-up, so a base-scale downward swipe can dismiss once.
 */
private suspend fun PointerInputScope.detectZoomGestures(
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
            shouldDismissZoomSwipe(
                startScale,
                cumulativePan,
                ZOOM_DISMISS_DISTANCE_DP.dp.toPx(),
                pointerCount,
            )
        ) {
            onDismiss()
        }
    }
}

/** Pinch-to-zoom, drag-to-pan, double-tap fit and base-scale swipe dismissal. [detail] is a
 *  sharper render of the same [bitmap], drawn in its place without disturbing the zoom. */
@Composable
internal fun ZoomableImage(
    bitmap: ImageBitmap,
    description: String,
    onDismiss: () -> Unit,
    state: ZoomState = remember { ZoomState() },
    detail: ImageBitmap? = null,
) {
    // Reset transform when the displayed bitmap changes (scrolling the series).
    LaunchedEffect(bitmap) { state.reset() }
    SideEffect { state.measure(content = IntSize(bitmap.width, bitmap.height)) }
    val zoomPercent = (state.scale * 100f).roundToInt()
    val zoomDescription = if (state.fitWidthScale > 1f + ZOOM_SCALE_EPSILON && state.isFitWidth) {
        "Fit to width, $zoomPercent%"
    } else {
        "Zoom $zoomPercent%"
    }

    Box(
        Modifier
            .fillMaxSize()
            .clipToBounds()
            .onSizeChanged { state.measure(viewport = it) }
            .pointerInput(state) {
                detectTapGestures(
                    onDoubleTap = { state.fitWidth() },
                )
            }
            .pointerInput(bitmap, state, onDismiss) {
                detectZoomGestures(
                    scaleAtStart = { state.scale },
                    onTransform = { pan, zoom -> state.transform(zoom, pan) },
                    onDismiss = onDismiss,
                )
            },
        contentAlignment = Alignment.Center,
    ) {
        Image(
            bitmap = detail ?: bitmap,
            contentDescription = description,
            contentScale = ContentScale.Fit,
            modifier = Modifier
                .fillMaxSize()
                .semantics {
                    stateDescription = zoomDescription
                    onClick(label = "Fit to width") {
                        state.fitWidth()
                        true
                    }
                }
                .graphicsLayer(
                    scaleX = state.scale,
                    scaleY = state.scale,
                    translationX = state.offset.x,
                    translationY = state.offset.y,
                ),
        )
    }
}

/** The gestures of [ZoomableImage] as buttons, for one hand, a switch or TalkBack. */
@Composable
internal fun ZoomControls(state: ZoomState) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        ViewerIconButton(Icons.Outlined.ZoomOut, "Zoom out", state.scale > 1f) { state.transform(1f / ZOOM_BUTTON_STEP) }
        Text(
            "${(state.scale * 100f).roundToInt()}%",
            color = Color.White,
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
        ViewerIconButton(Icons.Outlined.ZoomIn, "Zoom in", state.scale < state.maxScale) { state.transform(ZOOM_BUTTON_STEP) }
        ViewerIconButton(Icons.Outlined.FitScreen, "Fit width", !state.isFitWidth || state.offset != Offset.Zero) { state.fitWidth() }
    }
}

/** An icon button on the viewers' black canvas. */
@Composable
internal fun ViewerIconButton(icon: ImageVector, description: String, enabled: Boolean, onClick: () -> Unit) {
    IconButton(onClick = onClick, enabled = enabled) {
        Icon(icon, contentDescription = description, tint = Color.White.copy(alpha = if (enabled) 1f else 0.38f))
    }
}
