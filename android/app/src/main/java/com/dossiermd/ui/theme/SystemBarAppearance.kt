package com.dossiermd.ui.theme

import android.app.Activity
import android.content.ContextWrapper
import android.view.View
import android.view.Window
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.window.DialogWindowProvider
import androidx.core.view.WindowCompat

/** The app's own surface/theme controls system glyph contrast, independently of system dark mode. */
internal fun systemBarsUseDarkIcons(background: Color): Boolean = background.luminance() >= 0.5f

internal fun systemBarWindow(view: View): Window? {
    // Capture has a themed full-screen Dialog: change its window, not the Activity behind it.
    (view.parent as? DialogWindowProvider)?.let { return it.window }
    var context = view.context
    while (context is ContextWrapper) {
        if (context is Activity) return context.window
        context = context.baseContext
    }
    return (context as? Activity)?.window
}

@Composable
internal fun SystemBarAppearance(background: Color, restore: Color? = null) {
    val view = LocalView.current
    if (view.isInEditMode) return
    SideEffect { applySystemBarIcons(view, background) }
    // A screen with its own ground hands the bars back to the theme around it, which does not
    // recompose when that screen leaves.
    if (restore != null) DisposableEffect(view, restore) { onDispose { applySystemBarIcons(view, restore) } }
}

private fun applySystemBarIcons(view: View, background: Color) {
    val darkIcons = systemBarsUseDarkIcons(background)
    systemBarWindow(view)?.let { window ->
        WindowCompat.getInsetsController(window, view).apply {
            isAppearanceLightStatusBars = darkIcons
            isAppearanceLightNavigationBars = darkIcons
        }
    }
}
