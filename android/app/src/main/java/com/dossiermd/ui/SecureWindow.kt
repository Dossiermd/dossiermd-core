package com.dossiermd.ui

import android.view.Window
import android.view.WindowManager

/**
 * The one place `FLAG_SECURE` is written.
 *
 * It blocks screenshots and screen recording, and blanks the app's recent-apps thumbnail. The flag
 * was set inline in two places — `MainActivity.applySecureScreen` and Settings → Security's
 * "Block screenshots" toggle — which is exactly the duplication the canonical-component rule
 * exists to stop: two copies of a privacy control drift, and the one that drifts is the one nobody
 * is looking at.
 *
 * Whether it SHOULD be on is not decided here. That predicate is
 * `TokenStore.secureScreenEnabled()`: an explicit choice wins, otherwise it follows the app lock.
 */
fun Window.setSecure(on: Boolean) {
    if (on) {
        addFlags(WindowManager.LayoutParams.FLAG_SECURE)
    } else {
        clearFlags(WindowManager.LayoutParams.FLAG_SECURE)
    }
}
