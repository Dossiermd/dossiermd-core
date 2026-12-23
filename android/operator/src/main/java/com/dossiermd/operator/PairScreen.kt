package com.dossiermd.operator

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.core.content.ContextCompat
import com.dossiermd.ui.CameraScannerPreview
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError

@Composable
internal fun PairScreen(model: OperatorModel, prompt: FingerprintPrompt) {
    val context = LocalContext.current
    var scanning by remember { mutableStateOf(false) }
    // A new number starts a new camera, which reports one code only.
    var scan by remember { mutableIntStateOf(0) }
    var problem by remember { mutableStateOf<String?>(null) }
    var address by remember { mutableStateOf("") }
    var email by remember { mutableStateOf("") }
    var code by remember { mutableStateOf("") }
    var password by remember(model.locks) { mutableStateOf("") }
    var label by remember { mutableStateOf(Build.MODEL.orEmpty().take(64)) }
    val origin = consoleOrigin(address)

    val askCamera = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        scanning = granted
        if (!granted) problem = "The camera isn't allowed. Type the address and the code instead."
    }

    FrontPage("Pair this phone") {
        MutedText("In the console on your computer, open Your account and choose Pair a phone. Then scan the code it shows.")
        if (scanning) {
            androidx.compose.runtime.key(scan) {
                CameraScannerPreview(Modifier.fillMaxWidth().aspectRatio(4f / 3f)) { text ->
                    val pairing = parsePairing(text)
                    if (pairing == null) {
                        problem = "That isn't a pairing code from the operator console."
                        scan++
                    } else {
                        address = pairing.origin
                        email = pairing.email
                        code = pairing.code
                        problem = null
                        scanning = false
                    }
                }
            }
            TextButton(onClick = { scanning = false }) { Text("Stop scanning") }
        } else {
            OutlinedButton(
                onClick = {
                    problem = null
                    val allowed = ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA)
                    if (allowed == PackageManager.PERMISSION_GRANTED) scanning = true
                    else askCamera.launch(Manifest.permission.CAMERA)
                },
                enabled = !model.busy,
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Scan the pairing code") }
        }
        val free = !model.busy
        DossierTextField(address, "Console address", { address = it }, enabled = free, keyboardType = KeyboardType.Uri)
        DossierTextField(email, "Email", { email = it }, enabled = free, keyboardType = KeyboardType.Email)
        DossierTextField(code, "Pairing code", { code = it }, enabled = free, keyboardType = KeyboardType.Password)
        DossierTextField(password, "Password", { password = it }, enabled = free, password = true, keyboardType = KeyboardType.Password)
        DossierTextField(label, "Name for this phone", { label = it.take(64) }, enabled = free)
        if (origin != null) {
            Text("Your password goes to ${consoleHost(origin)}. Only continue if this is your own console.")
        } else if (address.isNotBlank()) {
            MutedText("Enter the address as your browser shows it, such as https://admin.example.com.")
        }
        WriteError(problem ?: model.message)
        Button(
            onClick = {
                problem = fingerprintProblem(context)
                if (problem == null && origin != null) {
                    model.pair(Pairing(origin, email.trim(), code.trim()), password, label.trim(), prompt)
                    password = ""
                }
            },
            enabled = free && origin != null && email.isNotBlank() && isPairingCode(code.trim()) &&
                password.isNotEmpty() && label.isNotBlank(),
            modifier = Modifier.fillMaxWidth(),
        ) { Text(if (model.busy) "Pairing…" else "Pair and unlock") }
    }
}
