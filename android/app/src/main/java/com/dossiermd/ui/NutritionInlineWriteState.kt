package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** One captured inline request until receipt or explicit cancellation; never retime a retry. */
internal class NutritionInlineWriteState(private val scope: CoroutineScope) {
    var pending by mutableStateOf(false); private set
    var busy by mutableStateOf(false); private set
    var error by mutableStateOf<String?>(null); private set
    var receipt by mutableStateOf<String?>(null)
    var receivedCount by mutableStateOf(0); private set
    private var request: (suspend () -> Unit)? = null
    private var completed: (() -> Unit)? = null
    private var failure = ""
    fun submit(message: String, request: suspend () -> Unit, onSuccess: () -> Unit) {
        if (pending) return
        this.request = request; completed = onSuccess; failure = message
        pending = true; receipt = null
        retry()
    }
    fun retry() {
        if (busy) return
        val captured = request ?: return
        busy = true
        scope.launch {
            try {
                captured()
                val done = completed
                clear(); receivedCount++
                done?.invoke()
            } catch (cancelled: CancellationException) { throw cancelled }
            catch (failure: Exception) { error = friendlyWriteError(failure, this@NutritionInlineWriteState.failure) }
            finally { busy = false }
        }
    }
    fun discard() { if (!busy) clear() }
    private fun clear() { pending = false; error = null; request = null; completed = null }
}

@Composable
internal fun rememberNutritionInlineWrite(scopeKey: Any): NutritionInlineWriteState = key(scopeKey) {
    val scope = rememberCoroutineScope()
    remember(scope) { NutritionInlineWriteState(scope) }
}

@Composable
internal fun NutritionInlineWriteStatus(write: NutritionInlineWriteState) {
    write.receipt?.let { MutedText(it) }
    if (write.busy) MutedText("Saving…")
    write.error?.let {
        // The shared seam for every nutrition inline write: one WriteError here is spoken on all
        // of them.
        com.dossiermd.ui.design.WriteError(it)
        Row {
            TextButton(enabled = !write.busy, onClick = write::retry) { Text("Retry") }
            TextButton(enabled = !write.busy, onClick = write::discard) { Text("Cancel") }
        }
    }
}
