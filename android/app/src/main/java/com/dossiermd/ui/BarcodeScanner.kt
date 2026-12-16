package com.dossiermd.ui

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import com.dossiermd.ui.design.FormDialog
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.common.InputImage
import java.util.concurrent.Executors

/**
 * Self-contained barcode scanner dialog: a CameraX PreviewView (hosted via
 * AndroidView) plus an ImageAnalysis analyzer running ML Kit's on-device barcode
 * scanner. Requests CAMERA at runtime; if denied (or no camera), falls back to a
 * manual text-entry field so a barcode can still be typed in. The camera is bound to
 * the composition lifecycle and unbound/shut down on close (DisposableEffect).
 *
 * On the first detected non-blank barcode it invokes [onDetected] once and the caller
 * dismisses; no sensitive data leaves the device — the lookup is a normal audited API
 * call by the caller.
 */
@Composable
fun BarcodeScannerDialog(
    onDetected: (String) -> Unit,
    onDismiss: () -> Unit,
    connectionCode: Boolean = false,
) {
    val context = LocalContext.current
    var hasCamera by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
                PackageManager.PERMISSION_GRANTED,
        )
    }
    var manual by remember { mutableStateOf("") }
    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted -> hasCamera = granted }

    LaunchedEffect(Unit) {
        if (!hasCamera) permissionLauncher.launch(Manifest.permission.CAMERA)
    }

    FormDialog(
        onDismissRequest = onDismiss,
        confirmButton = {
            // Manual entry fallback (always available, and the only path without camera).
            TextButton(
                enabled = manual.isNotBlank(),
                onClick = { onDetected(if (connectionCode) manual else manual.trim()) },
            ) { Text(if (connectionCode) "Use code" else "Look up") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text(if (connectionCode) "Scan connection code" else "Scan barcode") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (hasCamera) {
                    CameraScannerPreview(
                        modifier = Modifier.fillMaxWidth().aspectRatio(4f / 3f),
                        onBarcode = { onDetected(it) },
                    )
                    MutedText(if (connectionCode) CONNECTION_COPY.getValue("scanAlternative") else "Point the camera at a product barcode, or type it below.")
                } else {
                    MutedText(if (connectionCode) CONNECTION_COPY.getValue("scanAlternative") else "Camera unavailable — enter the barcode number manually.")
                    OutlinedButton(
                        onClick = { permissionLauncher.launch(Manifest.permission.CAMERA) },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Enable camera") }
                }
                OutlinedTextField(
                    value = manual,
                    onValueChange = { manual = it },
                    label = { Text(if (connectionCode) "Connection code" else "Barcode number") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
    )
}

/** The live camera preview + ML Kit analyzer, bound to the composition lifecycle. */
@Composable
private fun CameraScannerPreview(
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
