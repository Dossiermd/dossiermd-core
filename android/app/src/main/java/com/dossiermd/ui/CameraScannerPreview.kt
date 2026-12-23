package com.dossiermd.ui

import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.common.InputImage
import java.util.concurrent.Executors

/** The live camera preview + ML Kit analyzer, bound to the composition lifecycle. */
@Composable
internal fun CameraScannerPreview(
    modifier: Modifier = Modifier,
    onBarcode: (String) -> Unit,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val previewView = remember { PreviewView(context) }
    val analysisExecutor = remember { Executors.newSingleThreadExecutor() }
    val scanner = remember { BarcodeScanning.getClient() }
    // Latch so we only report the first detection (the dialog dismisses after).
    var reported by remember { mutableStateOf(false) }

    AndroidView(factory = { previewView }, modifier = modifier)

    DisposableEffect(Unit) {
        val lifetime = ScanGeneration()
        val generation = lifetime.begin()
        val providerFuture = ProcessCameraProvider.getInstance(context)
        var provider: ProcessCameraProvider? = null
        providerFuture.addListener({
            if (!lifetime.isCurrent(generation)) return@addListener
            provider = runCatching { providerFuture.get() }.getOrNull() ?: return@addListener
            val preview = Preview.Builder().build().also {
                it.setSurfaceProvider(previewView.surfaceProvider)
            }
            val analysis = ImageAnalysis.Builder()
                .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                .build()
            analysis.setAnalyzer(analysisExecutor) { proxy ->
                processFrame(scanner, proxy) { code ->
                    if (lifetime.isCurrent(generation) && !reported && code.isNotBlank()) {
                        reported = true
                        onBarcode(code)
                    }
                }
            }
            runCatching {
                provider?.unbindAll()
                provider?.bindToLifecycle(
                    lifecycleOwner,
                    CameraSelector.DEFAULT_BACK_CAMERA,
                    preview,
                    analysis,
                )
            }.onFailure { com.dossiermd.DevLog.w("BarcodeScanner", it) { "camera bind failed" } }
        }, ContextCompat.getMainExecutor(context))

        onDispose {
            lifetime.clear()
            runCatching { provider?.unbindAll() }
            runCatching { scanner.close() }
            analysisExecutor.shutdown()
        }
    }
}

/** Run ML Kit barcode detection over one CameraX frame, then close the proxy. */
@androidx.annotation.OptIn(androidx.camera.core.ExperimentalGetImage::class)
private fun processFrame(
    scanner: com.google.mlkit.vision.barcode.BarcodeScanner,
    proxy: ImageProxy,
    onCode: (String) -> Unit,
) {
    val media = proxy.image
    if (media == null) {
        proxy.close()
        return
    }
    val image = InputImage.fromMediaImage(media, proxy.imageInfo.rotationDegrees)
    scanner.process(image)
        .addOnSuccessListener { barcodes ->
            barcodes.firstOrNull { !it.rawValue.isNullOrBlank() }?.rawValue?.let(onCode)
        }
        .addOnCompleteListener { proxy.close() }
}

// TWIN: iOS Screens/BarcodeScanner.swift; web ScanQrDialog.tsx scanGeneration.
// Camera startup, detection and main-thread delivery all belong to this one scan lifetime.
internal class ScanGeneration {
    private val generation = java.util.concurrent.atomic.AtomicInteger(0)
    fun begin(): Int = generation.incrementAndGet()
    fun clear() { generation.incrementAndGet() }
    fun isCurrent(expected: Int): Boolean = generation.get() == expected
}
