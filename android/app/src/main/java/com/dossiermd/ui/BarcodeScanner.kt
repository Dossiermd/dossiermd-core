package com.dossiermd.ui

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.dossiermd.ui.design.FormDialog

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
