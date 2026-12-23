package com.dossiermd.operator

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.BrandMark
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError

/** The screen for the model's state. A lock takes every signed-in screen, with its dialogs, off the tree. */
@Composable
fun OperatorApp(model: OperatorModel, prompt: FingerprintPrompt) {
    when (val state = model.state) {
        OperatorState.NotPaired -> PairScreen(model, prompt)
        is OperatorState.Locked -> LockScreen(state, model, prompt)
        is OperatorState.Open -> ConsoleScreen(state, model, prompt)
    }
}

/** The frame of the two screens before sign-in. */
@Composable
internal fun FrontPage(title: String, content: @Composable ColumnScope.() -> Unit) {
    Column(
        Modifier.fillMaxSize().safeDrawingPadding().imePadding().verticalScroll(rememberScrollState()).padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Column(Modifier.widthIn(max = 480.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(16.dp)) {
            BrandMark(height = 40.dp)
            Text(
                title,
                style = MaterialTheme.typography.headlineMedium,
                modifier = Modifier.semantics { heading() },
            )
            content()
        }
    }
}

@Composable
private fun LockScreen(state: OperatorState.Locked, model: OperatorModel, prompt: FingerprintPrompt) {
    var password by remember(model.locks) { mutableStateOf("") }
    var unpairing by remember { mutableStateOf(false) }
    FrontPage("Console locked") {
        Text(consoleHost(state.paired.origin), style = MaterialTheme.typography.titleMedium)
        MutedText(state.paired.email)
        state.note?.let { Text(it) }
        if (state.passwordNeeded) {
            MutedText("Enter your password too. You're asked for it every 30 days and after it changes.")
            DossierTextField(
                password, "Password", { password = it },
                password = true, enabled = !model.busy, keyboardType = KeyboardType.Password,
            )
        }
        WriteError(model.message)
        Button(
            onClick = {
                model.unlock(password.takeIf { state.passwordNeeded }, prompt)
                password = ""
            },
            enabled = !model.busy && (!state.passwordNeeded || password.isNotEmpty()),
            modifier = Modifier.fillMaxWidth(),
        ) { Text(if (model.busy) "Unlocking…" else "Unlock with fingerprint") }
        TextButton(onClick = { unpairing = true }) { Text("Unpair this phone") }
    }
    if (unpairing) UnpairDialog(model) { unpairing = false }
}

@Composable
internal fun UnpairDialog(model: OperatorModel, onDismiss: () -> Unit) = ConfirmDialog(
    title = "Unpair this phone?",
    body = "The phone's key is deleted, and you need a new code from the console to pair it again. " +
        "Also remove the phone under Your account in the console.",
    confirmLabel = "Unpair",
    onConfirm = model::unpair,
    onDismiss = onDismiss,
    destructive = true,
)
