package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/** A settings/app intent can be absent or disabled even after a package availability check. */
internal class ExternalActivityAction(private val target: String = "health app or its settings") {
    var error by mutableStateOf<String?>(null)
        private set

    fun launch(action: () -> Unit) {
        error = null
        try { action() }
        catch (_: android.content.ActivityNotFoundException) {
            error = "Couldn't open the $target. Check that it is installed and enabled, then try again."
        }
        catch (_: SecurityException) {
            error = "This device blocked opening the $target. Check your device restrictions and try again."
        }
    }
}
